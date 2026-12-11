"""Agent boundaries retain redacted traceback chains while public responses stay generic."""
import asyncio
import io
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.agents.contracts import ExecutionContext
from backend.agents.test_gen import graph as test_gen
from backend.agents.test_gen.state import TestGenInput as GenInput
from backend.agents.bug_locator import graph as bug_locator
from backend.agents.bug_locator.state import BugLocatorInput
from backend.agents.code_review import graph as code_review
from backend.agents.code_review.state import ReviewInput
from backend.agents.repo_qa import graph as repo_qa
from backend.agents.repo_qa.state import RepoQAInput
from backend.core.exceptions import DevAgentBaseError
from backend.core.logger import SensitiveFormatter, request_id_context


@pytest.fixture(params=['test_gen','bug_locator','code_review','repo_qa'])
def agent(request,legacy_snapshot_catalog):
    context=ExecutionContext(user_id=uuid4(),session_id=uuid4(),request_id=uuid4())
    common={'repo_id':uuid4(),'session_id':context.session_id}
    if request.param in ('code_review', 'repo_qa'):
        review = request.param == 'code_review'
        return SimpleNamespace(module=code_review if review else repo_qa,
            builder='build_review_graph' if review else 'build_repo_qa_graph',
            runner=code_review.run_review if review else repo_qa.run_repo_qa,
            request=ReviewInput(**common, patch='test boundary') if review else RepoQAInput(**common, question='test boundary'),
            context=context, codes={'domain':'DEVAGENT_ERROR',
                'validation':'INVALID_INPUT' if review else 'INVALID_INPUT_OR_OUTPUT',
                'timeout':'REVIEW_FAILED' if review else 'REPO_QA_FAILED',
                'unexpected':'REVIEW_FAILED' if review else 'REPO_QA_FAILED'})
    if request.param=='test_gen':
        return SimpleNamespace(module=test_gen,builder='build_test_gen_graph',runner=test_gen.run_test_gen,
            request=GenInput(**common,commit='a'*40,path='sample.py',expected_behavior='return input'),context=context,
            codes={'domain':'DEVAGENT_ERROR','validation':'INVALID_GENERATION_OR_TIMEOUT',
                   'timeout':'INVALID_GENERATION_OR_TIMEOUT','unexpected':'TEST_GEN_FAILED'})
    return SimpleNamespace(module=bug_locator,builder='build_bug_locator_graph',runner=bug_locator.run_bug_locator,
        request=BugLocatorInput(**common,traceback='ValueError: invalid input'),context=context,
        codes={'domain':'DEVAGENT_ERROR','validation':'INVALID_INPUT_OR_OUTPUT',
               'timeout':'MODEL_TIMEOUT','unexpected':'BUG_LOCATOR_FAILED'})


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['domain','validation','timeout','unexpected'])
async def test_exception_chain_and_task_id_are_logged_but_not_returned(agent,kind,monkeypatch,caplog):
    if kind=='validation':
        try:type(agent.request).model_validate({})
        except ValidationError as exc:error=exc
    else:
        cls={'domain':DevAgentBaseError,'timeout':TimeoutError,'unexpected':RuntimeError}[kind]
        error=cls('provider detail Authorization: Bearer hidden-log-token')
        if kind=='domain':error.retryable=True
    async def broken(*args,**kwargs):
        try:raise ValueError('root detail password=hidden-log-password')
        except ValueError as cause:raise error from cause
    monkeypatch.setattr(agent.module,agent.builder,lambda:SimpleNamespace(ainvoke=broken))
    output=io.StringIO();handler=logging.StreamHandler(output)
    handler.setFormatter(SensitiveFormatter('%(request_id)s %(message)s'))
    logger=logging.getLogger(agent.module.__name__)
    monkeypatch.setattr(logger,'handlers',[handler]);monkeypatch.setattr(logger,'propagate',False)
    with caplog.at_level(logging.ERROR,logger=logger.name),request_id_context('outer-http-request'):
        response=await agent.runner(agent.request,context=agent.context)
    text=output.getvalue();public=response.model_dump_json()
    assert response.status=='failed' and response.error.code==agent.codes[kind] and response.data is None
    assert response.error.retryable==(kind=='domain' or kind=='timeout' and agent.module is bug_locator)
    assert str(agent.context.request_id) in text and 'outer-http-request' not in text
    assert 'Traceback (most recent call last)' in text and 'root detail' in text
    assert type(error).__name__ in text and 'direct cause' in text
    assert 'hidden-log-password' not in text and 'hidden-log-token' not in text
    assert 'Traceback' not in public and 'root detail' not in public and 'provider detail' not in public
    assert 'hidden-log-password' not in public and 'hidden-log-token' not in public


@pytest.mark.asyncio
async def test_cancellation_is_not_converted_into_an_agent_error(agent,monkeypatch):
    async def cancelled(*args,**kwargs):raise asyncio.CancelledError()
    monkeypatch.setattr(agent.module,agent.builder,lambda:SimpleNamespace(ainvoke=cancelled))
    with pytest.raises(asyncio.CancelledError):
        await agent.runner(agent.request,context=agent.context)


@pytest.mark.asyncio
@pytest.mark.parametrize('use_mcp', [False, True])
async def test_runner_errors_are_logged_before_conversion_to_execution_status(use_mcp, monkeypatch, caplog):
    from backend.agents.test_gen import nodes
    from backend.core import test_runner
    from backend.mcp import client

    context = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4(), use_mcp=use_mcp)
    error = DevAgentBaseError('private runner detail password=hidden-runner-password')
    def broken(*args, **kwargs):
        raise error
    async def broken_mcp(*args, **kwargs):
        raise error
    monkeypatch.setattr(test_runner, 'run_pytest', broken)
    monkeypatch.setattr(client, 'call_mcp_tool', broken_mcp)
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(SensitiveFormatter('%(request_id)s %(message)s'))
    logger = logging.getLogger(nodes.__name__)
    monkeypatch.setattr(logger, 'handlers', [handler])
    monkeypatch.setattr(logger, 'propagate', False)
    with caplog.at_level(logging.ERROR, logger=logger.name), request_id_context(str(context.request_id)):
        result = await nodes.execute_tests_node({'input': {'profile': 'python_basic'}}, SimpleNamespace(context=context))
    text = output.getvalue()
    assert result['execution']['execution_status'] == ('unverified' if use_mcp else 'environment_error')
    assert 'private runner detail' not in str(result) and 'hidden-runner-password' not in str(result)
    assert 'Traceback (most recent call last)' in text and 'private runner detail' in text
    assert str(context.request_id) in text and 'hidden-runner-password' not in text
