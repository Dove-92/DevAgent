"""Offline policy, evidence and admission regressions; not public-repository acceptance."""
from datetime import datetime, timezone
import hashlib

import pytest
from pydantic import ValidationError

from backend.core.repository_assessment import TreeEntry, GithubSourceMetadata, assess_repository
from backend.core.repository_scoring import weighted_score, grade_score, enforce_repository_scope, ScopeScoring
from backend.core.repo_errors import RepositoryScopeRejected


def assessment(files):
    blobs = {hashlib.sha1((path + content).encode()).hexdigest(): content for path, content in files.items()}
    entries = [TreeEntry(path=path, mode='100644', object_id=hashlib.sha1((path + content).encode()).hexdigest(),
                         size=len(content.encode())) for path, content in files.items()]
    return entries, assess_repository('a' * 40, entries, blobs.__getitem__)


def metadata(files):
    entries, facts = assessment(files)
    return GithubSourceMetadata(repository_owner='fixture', repository_name='repository', default_branch='main',
                                fetched_commit='a'*40, fetched_at=datetime.now(timezone.utc), tree=entries,
                                assessment=facts).model_dump(mode='json')


@pytest.mark.parametrize('score,grade', [(0,'low'),(29,'low'),(29.99,'low'),(30,'medium'),(69,'medium'),
                                       (69.999,'medium'),(70,'high'),(100,'high')])
def test_fixed_boundaries(score, grade):
    assert weighted_score(dict.fromkeys('DTPA',score)) == score
    assert grade_score(score) == grade


def test_fixed_four_dimensional_weights_and_invalid_numbers():
    assert weighted_score({'D':80,'T':100,'P':75,'A':87.5}) == 85.875
    for values in ({'D':100},dict.fromkeys('DTPA',101),dict.fromkeys('DTPA',float('nan'))):
        with pytest.raises(ValueError): weighted_score(values)


def test_complete_python_industry_is_high_and_source_evidence_preserved():
    _, facts = assessment({'pyproject.toml':'[project]\nname="payment"\n',
                          'finance/payments.py':'import json\ndef payment(value):\n    return json.dumps(value)\n',
                          'tests/test_payment.py':'def test_payment():\n    assert True\n'})
    assert facts.grade=='high' and facts.scoring.evidence_status=='sufficient'
    assert facts.scoring.dimensions['D'].score==80
    assert facts.scoring.dimensions['T'].score==100
    assert facts.scoring.dimensions['P'].score==100
    assert facts.scoring.dimensions['A'].score==100
    assert facts.score==94
    assert facts.scoring.modules[0].agents['test_gen']=='professional'
    assert all(d.evidence and d.basis for d in facts.scoring.dimensions.values())


def test_mixed_privacy_and_industry_modules_are_not_rejected():
    _, facts = assessment({'pyproject.toml':'[project]\nname="mixed"\n',
        'privacy/client.py':'import secretflow\ndef encrypt(x):\n    return secretflow.to(x)\n',
        'medical/invoice.py':'def invoice(x):\n    return x + 1\n'})
    assert facts.score>=30 and facts.scoring.dimensions['D'].score==90
    assert {m.relationship for m in facts.scoring.modules}=={'specialist','general_development'}
    assert facts.scoring.modules[1].agents['test_gen']=='partial'


def test_cpp_privacy_relevance_does_not_claim_python_execution():
    _, facts = assessment({'CMakeLists.txt':'project(secure)\n','src/seal/main.cpp':'#include <seal/seal.h>\nint main(){return 0;}\n'})
    assert facts.scoring.evidence_status=='sufficient'
    assert facts.scoring.dimensions['D'].score==100
    assert facts.scoring.dimensions['T'].score==40
    assert facts.scoring.modules[0].agents=={'code_review':'partial','repo_qa':'unsupported',
                                           'test_gen':'unsupported','bug_locator':'unsupported'}


@pytest.mark.parametrize('files', [
    {'README.md':'Software source code to come later.\n'},
    {'README.md':'A lovely poem\n'},
    {'pyproject.toml':'[project]\n','main.py':'version https://git-lfs.github.com/spec/v1\n'},
    {'pyproject.toml':'[project]\n','main.py':'def broken(:\n'},
    {'main.py':'def hello():\n    return 1\n'},
    {'README.md':'Ruby application\n','main.rb':'puts "hello"\n'},
    {'python.md':'Python decorators wrap functions.\n','git.md':'Git commits preserve history.\n'},
])
def test_missing_source_or_manifest_does_not_become_zero(files):
    result=metadata(files);facts=result['assessment']
    assert facts['score'] is None and facts['grade'] is None
    assert facts['scoring']['missing_evidence'] and facts['scoring']['dimensions']=={}
    assert facts['scoring']['professional_tasks_allowed'] is None
    enforce_repository_scope(result)


def test_complete_nontechnical_documents_are_low_and_friendly_rejection():
    result=metadata({'poem.md':'The spring rain falls softly.\n','song.txt':'The moon shines over the river.\n'})
    assert result['assessment']['score']==0 and result['assessment']['grade']=='low'
    with pytest.raises(RepositoryScopeRejected,match='低于30分'):
        enforce_repository_scope(result)


def test_partial_unsampled_modules_and_submodules_need_more_evidence():
    files={'pyproject.toml':'[project]\n',**{f'module{i:02}/main.py':'def f():\n    return 1\n' for i in range(30)}}
    _, facts=assessment(files)
    assert facts.score is None and facts.scoring.evidence_status=='partial'
    assert any('module' in missing for missing in facts.scoring.missing_evidence)


def test_mixed_language_module_does_not_hide_python_support():
    _, facts=assessment({'pyproject.toml':'[project]\n','main.py':'def f():\n    return 1\n',
                          'main.cpp':'int main(){return 0;}\n'})
    assert facts.scoring.modules[0].languages==['C++','Python']
    assert set(facts.scoring.modules[0].agents.values())=={'partial'}


def test_symlink_or_unparseable_sample_cannot_produce_formal_score():
    entries,facts=assessment({'pyproject.toml':'[project]\n','good.py':'def f():\n    return 1\n',
                              'bad.py':'def broken(:\n'})
    assert facts.score is None and facts.scoring.evidence_status=='partial'
    from backend.core.repository_scoring import score_repository
    from backend.core.repository_assessment import module_path,LANGUAGES
    entries.append(TreeEntry(path='linked.py',mode='120000',object_id='b'*40,size=10))
    audit=score_repository(entries,facts.observations,facts.evidence,module_path,LANGUAGES,[])
    assert audit.score is None and any('链接' in m for m in audit.missing_evidence)


def test_cross_contract_tampering_legacy_and_threshold_admission():
    original=metadata({'poem.md':'The spring rain falls softly.\n','song.txt':'The moon shines over the river.\n'})
    for score in (29,30,69,70):
        import copy
        value=copy.deepcopy(original);facts=value['assessment'];scoring=facts['scoring']
        for d in scoring['dimensions'].values():d['score']=score
        scoring.update(score=score,grade=grade_score(score),professional_tasks_allowed=score>=30)
        facts.update(score=score,grade=grade_score(score))
        GithubSourceMetadata.model_validate(value)
        if score<30:
            with pytest.raises(RepositoryScopeRejected): enforce_repository_scope(value)
        else: enforce_repository_scope(value)
    altered={**original['assessment']['scoring'],'evidence_status':'partial','missing_evidence':['code']}
    with pytest.raises(ValidationError):ScopeScoring.model_validate(altered)
    legacy=original['assessment'];legacy.update(scoring=None,score=None,grade=None,status='awaiting_scoring_policy')
    enforce_repository_scope(original)
    enforce_repository_scope({})
