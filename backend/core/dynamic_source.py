"""Reuse fixed Git blobs/chunks for approved public snapshots; no indexing or writes."""
from pathlib import Path

from backend.core.repo_access import GitRepository,RepositoryCatalog,failure,source_repository
from backend.core.repository_assessment import GithubSourceMetadata


def workcopy_snapshot(record, settings, commit=None, binding=None):
    from backend.agents.contracts import RepositorySnapshot
    from backend.core.repository_assessment import WorkcopyMetadata, TechnicalAssessment, assess_repository
    from backend.core.github_repository import snapshot_tree
    from backend.core.workcopies import local_git
    metadata = WorkcopyMetadata.model_validate(record.source_metadata)
    if binding is None and metadata.pending_save:
        raise failure('WORKCOPY_SAVE_INCOMPLETE', '请先完成未结束的正式版本保存；已有任务仍使用原固定版本。')
    commit = commit or (binding.commit if binding else metadata.current_commit)
    git = source_repository(record, settings, commit)
    git.ensure_unchanged(commit)
    if binding:
        if (binding.repository_id != record.id or binding.workspace_id != metadata.workspace_id
                or binding.commit != commit or binding.origin_repository_id != metadata.origin.repository_id
                or binding.base_commit != metadata.origin.base_commit):
            raise failure('WORKCOPY_COMMIT_MISMATCH', '当前任务已绑定另一正式版本，请明确选择版本后重新提交。')
        assessment = TechnicalAssessment.model_validate(binding.assessment)
    else:
        assessment = assess_repository(commit, snapshot_tree(local_git(git.root), commit), git.read_blob)
    if assessment.commit != commit:
        raise failure('WORKCOPY_COMMIT_MISMATCH', '审核证据与任务版本不一致。')
    audit = assessment.scoring
    if audit is None or audit.evidence_status != 'sufficient' or audit.score is None:
        raise failure('REPOSITORY_ASSESSMENT_REQUIRED', '正式版本的证据不足，请补充源码后保存并重新审核；未按低分拒绝。')
    if audit.score < 30:
        from backend.core.repo_errors import RepositoryScopeRejected
        raise RepositoryScopeRejected(audit.recommendation)
    return RepositorySnapshot(repository_id=record.id, workspace_id=metadata.workspace_id, commit=commit,
        origin_repository_id=metadata.origin.repository_id, base_commit=metadata.origin.base_commit,
        assessment=assessment.model_dump(mode='json'))


def bind_task_snapshot(settings, user_id, repo_id, payload, task_type):
    """Resolve before queuing, under the existing owner/source lock."""
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.read_locked(repo_id, user_id) as session:
            if session.record.source_metadata.get('source_kind') != 'user_workcopy':
                return None
            inputs = [payload.get('code_review', {}), payload.get('test_gen', {})] if task_type == 'review_then_test' else [payload]
            commits = {p.get('commit') or p.get('context_commit') for p in inputs if isinstance(p, dict)} - {None}
            if len(commits) > 1:
                raise failure('WORKCOPY_COMMIT_MISMATCH', '同一任务只能使用一个正式Commit。')
            return workcopy_snapshot(session.record, settings, next(iter(commits), None))
    finally:
        catalog.close()


def approved_snapshot(record, context=None, commit=None):
    raw=getattr(record,'source_metadata',{}) or {}
    if raw.get('source_kind') == 'user_workcopy':
        from types import SimpleNamespace
        from backend.config import get_settings
        from backend.core.repository_assessment import TechnicalAssessment
        binding = getattr(context, 'repository_snapshot', None)
        if binding is None:
            from backend.core.repo_errors import WorkcopyExecutionDisabled
            raise WorkcopyExecutionDisabled('工作副本任务缺少可信的正式版本绑定，请重新提交；不能按普通仓库执行。')
        binding = workcopy_snapshot(record, get_settings(), commit, binding)
        return SimpleNamespace(fetched_commit=binding.commit,
            assessment=TechnicalAssessment.model_validate(binding.assessment))
    if not raw or raw.get('source_kind')!='public_github':
        return None  # Legacy local repositories retain their original index/task rules.
    try:
        metadata=GithubSourceMetadata.model_validate(raw)
    except ValueError:
        raise failure('REPOSITORY_ASSESSMENT_REQUIRED','动态仓库审核记录不完整，请补充证据后重新审核。') from None
    audit=metadata.assessment.scoring
    if audit is None or audit.evidence_status!='sufficient' or audit.score is None:
        raise failure('REPOSITORY_ASSESSMENT_REQUIRED','该仓库证据尚不充分，等待补充审核材料；未按低分拒绝，也不会进入专业任务。')
    from backend.core.repository_scoring import enforce_repository_scope
    enforce_repository_scope(raw)
    return metadata


def agent_snapshot(request,context,agent):
    """Audit the current owner before any professional model/tool execution."""
    if not getattr(request,'repo_id',None):return None
    from backend.config import get_settings
    catalog=RepositoryCatalog(get_settings())
    try:
        with catalog.read_locked(request.repo_id,context.user_id) as session:
            commit=getattr(request,'commit',None) or getattr(request,'context_commit',None)
            metadata=approved_snapshot(session.record,context,commit)
            if metadata is None:return None
            commit=getattr(request,'commit',None) or getattr(request,'context_commit',None)
            if commit is not None and commit!=metadata.fetched_commit:
                raise failure('GITHUB_COMMIT_MISMATCH','任务版本与实际审核的固定Commit不同，请使用登记版本。')
            git=source_repository(session.record,catalog.settings,metadata.fetched_commit)
            git.ensure_unchanged(metadata.fetched_commit)
            if agent=='test_gen' and not request.path.endswith('.py'):
                raise failure('TARGET_UNSUPPORTED','当前测试生成与沙箱仅支持Python目标；该语言未生成或执行测试。')
            audit=metadata.assessment.scoring
            return {'commit':metadata.fetched_commit,'grade':audit.grade,'score':audit.score,
                'notice':audit.recommendation+' 仓库源码是项目事实依据；公共技术知识和历史Report独立标识。',
                'modules':[m.model_dump(mode='json') for m in audit.modules]}
    finally:catalog.close()


def scope_messages(state):
    from langchain_core.messages import HumanMessage
    scope=state.get('repository_scope')
    if not scope:return []
    return [HumanMessage(content='后台仓库范围审核（能力边界，不是源码证据）：\n'+scope['notice']+
        '\n只分析本轮实际取得的源码/证据；不支持的模块明确说明。中等符合度的其他技术解释属于通用模型辅助，不承诺执行。')]


def scope_warnings(scope):
    return ['SCOPE_MEDIUM: '+scope['notice']] if scope and scope['grade']=='medium' else []


def direct_qa_context(request,context,session,catalog,paths,symbols,tool_sources=()):
    """Bounded transient AST/Markdown evidence, never persisted in either Milvus namespace."""
    from time import perf_counter
    from backend.core.code_loader import chunk_source,verify_chunk
    from backend.core.reranker import RankedDocument
    from backend.core.source_context import assemble_context
    from backend.agents.repo_qa.evidence import direct_definitions,local_helpers,definition_matches
    metadata=approved_snapshot(session.record,context,getattr(request,'commit',None))
    if metadata is None:raise failure('INDEX_NOT_READY','Index the registered local repository before querying.')
    started=perf_counter();commit=metadata.fetched_commit
    git=source_repository(session.record,catalog.settings,commit)
    git.ensure_unchanged(commit);files=git.files(commit)
    for path in paths:
        if path not in files:raise failure('PATH_DENIED','Requested source path is unavailable in this snapshot.')
    for source in tool_sources:
        if source.repository!=request.repo_id or source.commit!=commit:
            raise failure('INVALID_SOURCE','Tool hint belongs to another repository or Commit.')
    priority=list(dict.fromkeys([*paths,*[s.file_path for s in tool_sources],
        *[p for p in files if Path(p).name.lower()=='readme.md'],*sorted(files)]))
    candidates=[];read_bytes=0;read_files=0;warnings=['DIRECT_SOURCE: 未使用仓库向量索引；仅使用本轮固定Commit的有界源码证据。']
    for path in priority:
        if path not in files:continue
        if read_files==30 or len(candidates)>=300:
            warnings.append('DIRECT_SOURCE_LIMIT: 文件或片段预算已达到，请指定文件/符号缩小问题。');break
        content=git.read_blob(files[path]);read_files+=1;read_bytes+=len(content.encode())
        if read_bytes>512*1024:
            warnings.append('DIRECT_SOURCE_LIMIT: 源码读取超过512KiB预算，请缩小范围。');break
        chunks,_=chunk_source(request.repo_id,commit,path,content)
        for chunk in chunks:
            if len(candidates)==300:break
            candidates.append(chunk)
    definitions=direct_definitions(candidates,symbols,paths)
    selected=[]
    if symbols and len(definitions)==len(symbols):
        selected=list(definitions)
        for definition in definitions:
            for name in local_helpers(definition):
                matches=[c for c in candidates if c.source.file_path==definition.source.file_path and definition_matches(c,name)]
                if len(matches)==1:selected.extend(matches)
    elif not symbols:
        if paths:selected=[c for c in candidates if c.source.file_path in paths]
        else:
            # With no concrete code target, README supports repository overview only.
            selected=[c for c in candidates if Path(c.source.file_path).name.lower()=='readme.md']
            warnings.append('DIRECT_SOURCE_OVERVIEW: 未指定唯一源码符号，仅提供README范围；未覆盖的问题应说明证据不足。')
    else:warnings.append('DIRECT_SOURCE_AMBIGUOUS: 指定定义缺失、重复或超出采样范围；请补充文件路径。')
    selected=list({c.id:c for c in selected}.values())
    for chunk in selected:verify_chunk(chunk,git,files)
    # The assembler needs an ordering wrapper; 0 is not reported as a semantic confidence.
    text,sources,notes=assemble_context([RankedDocument(c,0.0,False) for c in selected])
    git.ensure_unchanged(commit)
    return {'resolved_commit':commit,'ranked_chunks':[], 'context_text':text,
        'selected_sources':[s.model_dump(mode='json') for s in sources],
        'evidence_status':'sufficient' if sources else 'insufficient',
        'retrieval_metadata':{'commit':commit,'candidates':len(candidates),'reranked':0,'top_score':None,
            'elapsed_ms':(perf_counter()-started)*1000},'warnings':warnings+notes}
