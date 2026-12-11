"""Versioned, deterministic intake rubric; potential support is not execution proof."""
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from backend.agents.contracts import ContractModel, ContentHash, RelativePath

POLICY = 'scope-v1'
AGENTS = ('code_review', 'repo_qa', 'test_gen', 'bug_locator')
WEIGHTS = {'D': Decimal('.30'), 'T': Decimal('.25'), 'P': Decimal('.20'), 'A': Decimal('.25')}


def weighted_score(dimensions):
    if set(dimensions) != set(WEIGHTS):
        raise ValueError('Exactly D/T/P/A are required.')
    values = {key: Decimal(str(value)) for key, value in dimensions.items()}
    if any(not value.is_finite() or not 0 <= value <= 100 for value in values.values()):
        raise ValueError('Dimensions must be finite scores between 0 and 100.')
    return float(sum(WEIGHTS[key] * value for key, value in values.items()))


def grade_score(score):
    value = Decimal(str(score))
    if not value.is_finite() or not 0 <= value <= 100:
        raise ValueError('Invalid score.')
    return 'low' if value < 30 else 'medium' if value < 70 else 'high'


class FileObservation(ContractModel):
    path: RelativePath
    content_hash: ContentHash
    language: str | None
    role: Literal['source', 'manifest', 'document']
    lines: int = Field(ge=0)
    syntax_ok: bool | None = None
    imports: list[str] = Field(default_factory=list)
    symbols: int = Field(default=0, ge=0)
    software_reference: bool = False


class DimensionScore(ContractModel):
    score: float = Field(ge=0, le=100, allow_inf_nan=False)
    basis: str
    evidence: list[str]


class ModuleSupport(ContractModel):
    path: str
    languages: list[str] = Field(default_factory=list)
    relationship: Literal['specialist', 'general_development', 'nontechnical', 'unknown']
    agents: dict[str, Literal['professional', 'partial', 'unsupported']]
    evidence: list[str]
    limitations: list[str]

    @model_validator(mode='after')
    def four_agents(self):
        if set(self.agents)!=set(AGENTS):
            raise ValueError('Each module must describe all four existing Agents.')
        return self


class ScopeScoring(ContractModel):
    policy_version: Literal['scope-v1'] = POLICY
    evidence_status: Literal['sufficient', 'partial', 'insufficient']
    missing_evidence: list[str]
    dimensions: dict[str, DimensionScore] = Field(default_factory=dict)
    modules: list[ModuleSupport]
    score: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    grade: Literal['low', 'medium', 'high'] | None = None
    professional_tasks_allowed: bool | None = None
    recommendation: str

    @model_validator(mode='after')
    def consistent_score(self):
        if self.evidence_status != 'sufficient':
            if (self.score is not None or self.grade is not None or self.dimensions
                    or self.professional_tasks_allowed is not None or not self.missing_evidence):
                raise ValueError('Incomplete evidence cannot produce a formal score or refusal.')
        elif (self.missing_evidence or self.score is None
              or self.score != weighted_score({k: v.score for k, v in self.dimensions.items()})
              or self.grade != grade_score(self.score)
              or self.professional_tasks_allowed != (self.score >= 30)):
            raise ValueError('Formal score, grade and permission must match the fixed policy.')
        return self


def is_core(path, languages):
    parts = path.lower().split('/')
    return (path in languages and not any(p in ('docs', 'doc', 'tests', 'test', '.github') for p in parts)
            and parts[-1] not in ('setup.py', 'conf.py', 'conftest.py'))


def score_repository(entries, observations, evidence, module_path, languages, notes):
    """Score observed implementation modules equally, never raw file percentages or industry labels."""
    regular = [e for e in entries if e.mode in ('100644', '100755')]
    # The caller provides the complete extension->language mapping, including the dot.
    from pathlib import PurePosixPath
    language_paths = {e.path: languages[PurePosixPath(e.path).suffix.lower()] for e in regular
                      if PurePosixPath(e.path).suffix.lower() in languages}
    core = [e for e in regular if is_core(e.path, language_paths)]
    observed = {f.path: f for f in observations if f.role == 'source' and f.lines > 0 and f.syntax_ok is not False}
    groups = sorted({module_path(e.path) for e in core})
    missing = []
    for group in groups:
        if not any(f.path in observed and module_path(f.path) == group for f in core):
            missing.append('缺少可解析的实现源码模块：' + group)
    if any(e.mode == '160000' for e in entries):
        missing.append('子模块源码未获取，需补充其固定版本的实现证据。')
    if any(e.mode == '120000' for e in entries):
        missing.append('链接目标未读取，需补充不依赖链接的实际文件证据。')
    if any('LFS_POINTER_ONLY' in n or 'SOURCE_ENCODING_UNSUPPORTED' in n for n in notes):
        missing.append('存在 LFS 指针或无法读取的采样文件，需补充实际正文。')
    if any('PYTHON_PARSE_UNAVAILABLE' in n for n in notes):
        missing.append('采样 Python 源码无法解析，需补充兼容当前分析环境的源码或语法说明。')
    manifests = [f for f in observations if f.role == 'manifest' and f.lines]
    nontechnical = (not language_paths and len(observations) >= 2 and
                    len(observations) == len(regular) and all(f.role == 'document' and f.lines for f in observations)
                    and not evidence and not any(f.software_reference for f in observations))
    if core and not manifests:
        missing.append('缺少构建或依赖声明，需补充可核对的项目技术栈材料。')
    if not core and not nontechnical:
        missing.append('未取得实际实现源码；仅有说明、测试或不识别的文件不能证明仓库不相关。')
    modules = []
    module_scores = []
    for group in groups:
        files = [observed[e.path] for e in core if module_path(e.path) == group and e.path in observed]
        relevant = [e for e in evidence if e.path in {f.path for f in files}
                    and e.basis in ('source_import', 'source_term') and e.direction in ('secretflow', 'privacy', 'interop')]
        module_languages = sorted({language_paths[e.path] for e in core if module_path(e.path)==group})
        python = module_languages == ['Python'] and bool(files)
        mixed_python = 'Python' in module_languages and not python
        # Only standard-library/local imports can support potential execution in python311-basic.
        import sys
        local = {p.split('/')[0] for p in language_paths}
        local |= {PurePosixPath(p).stem for p in language_paths}
        local |= {p.split('/')[1] for p in language_paths if p.startswith('src/') and len(p.split('/')) > 2}
        external = sorted({name.split('.')[0] for f in files for name in f.imports
                           if name.split('.')[0] not in sys.stdlib_module_names | local | {'__future__'}})
        capabilities = dict(zip(AGENTS, ('professional', 'professional', 'partial' if external else 'professional', 'professional')
                                if python else ('partial', 'unsupported', 'unsupported', 'unsupported')))
        if mixed_python:
            capabilities = dict.fromkeys(AGENTS, 'partial')
        if not files:
            capabilities = dict.fromkeys(AGENTS, 'unsupported')
        refs = [f'{f.path}:1-{f.lines} sha256:{f.content_hash}' for f in files]
        modules.append(ModuleSupport(path=group, languages=module_languages, relationship='specialist' if relevant else
                                     'general_development' if files else 'unknown', agents=capabilities,
                                     evidence=refs + [f'evidence:{e.id}' for e in relevant], limitations=[
                                         '潜在能力，不是执行验收；Review 需要真实 Diff，QA 仍需 ready 索引，定位需要日志。',
                                         'TestGen 仅支持可导入的 Python 目标、现有大小限制及 python311-basic；不自动安装依赖。',
                                         '未验证外部依赖：' + ', '.join(external) if external else
                                         '混合模块仅 Python 部分具有源码工具支持；其他语言不在现有读取/pytest 白名单。' if mixed_python else
                                         '非 Python 源码不在现有源码读取/pytest 执行白名单。' if not python else
                                         '仅核对已采样源码的导入，不证明所有间接依赖或测试均可执行。']))
        analysis = sum(70 if language=='Python' else 40 for language in module_languages)/len(module_languages)
        module_scores.append((100 if relevant else 80, analysis + (30 if python and not external else 0),
                              sum({'professional': 100, 'partial': 50, 'unsupported': 0}[s] for s in capabilities.values()) / 4))
    if nontechnical:
        modules = [ModuleSupport(path='<documents>', relationship='nontechnical',
                    agents=dict.fromkeys(AGENTS, 'unsupported'), evidence=[f.path for f in observations],
                    limitations=['已完整读取本有界快照中的文档；未发现研发任务源码或技术信号。'])]
    sufficient = not missing and (bool(core) or nontechnical)
    status = 'sufficient' if sufficient else 'partial' if observed or evidence else 'insufficient'
    dimensions = {}
    if sufficient:
        refs = [f'{f.path} sha256:{f.content_hash}' for f in observations]
        def average(index):
            return round(sum(s[index] for s in module_scores) / len(module_scores), 4) if module_scores else 0
        structure = (25 * sum((bool(manifests), bool(groups), any(f.symbols for f in observations),
                               any('/test' in '/' + e.path.lower() or e.path.endswith('.proto') for e in regular)))) if core else 0
        for key, value, basis in (
            ('D', average(0), '实现模块等权：有源码专业技术证据100，通用研发实现80；不按金融/医疗等行业名称扣分。'),
            ('T', average(1), '实现模块等权：Python源码分析70、其他已识别语言Diff参考40；采样Python无外部导入加30。'),
            ('P', structure, '依赖构建声明、实现模块、源码符号、测试/协议结构各25；均使用目录或正文证据。'),
            ('A', average(2), '模块等权，再对四Agent潜在能力等权：专业100、部分50、暂不支持0；不承诺执行成功。')):
            dimensions[key] = DimensionScore(score=value, basis=basis, evidence=refs)
    total = weighted_score({k: v.score for k, v in dimensions.items()}) if sufficient else None
    grade = grade_score(total) if total is not None else None
    recommendation = ('证据不足，暂不生成正式评分或自动拒绝；请补充列明材料。' if not sufficient else
                      '符合度低于30分，暂不进入专业任务；可不绑定该仓库继续一般对话。' if grade == 'low' else
                      '部分内容由专业 Agent 处理，其他内容可能依赖通用大模型，回答能力和准确性存在差异。' if grade == 'medium' else
                      '允许进入专业研发协作流程；各模块语言、工具及任务材料限制仍适用，不承诺所有任务均可执行。')
    return ScopeScoring(evidence_status=status, missing_evidence=missing, dimensions=dimensions,
                        modules=modules, score=total, grade=grade,
                        professional_tasks_allowed=(total >= 30) if total is not None else None,
                        recommendation=recommendation)


def enforce_repository_scope(source_metadata, *, allow_workcopy_read=False):
    """Call only after the caller has selected the current user's repository."""
    from pydantic import ValidationError
    from backend.core.repository_assessment import GithubSourceMetadata
    from backend.core.repo_errors import RepositoryScopeRejected
    if not source_metadata:
        return
    if isinstance(source_metadata, dict) and source_metadata.get('source_kind') == 'user_workcopy':
        from backend.core.repository_assessment import WorkcopyMetadata
        from backend.core.repo_errors import failure
        try:
            WorkcopyMetadata.model_validate(source_metadata)
        except ValueError:
            raise failure('WORKCOPY_INVALID', '工作副本来源记录不完整，请联系管理员核查；未覆盖任何文件。') from None
        if not allow_workcopy_read:
            from backend.core.repo_errors import WorkcopyExecutionDisabled
            raise WorkcopyExecutionDisabled('工作副本支持用户草稿和正式版本保存；尚未开放专业任务或索引。')
        return
    try:
        metadata = GithubSourceMetadata.model_validate(source_metadata)
    except ValidationError:
        return  # Legacy/unconfirmed records are not confirmed low scores.
    scoring = metadata.assessment.scoring
    if scoring and scoring.evidence_status == 'sufficient' and scoring.score < 30:
        raise RepositoryScopeRejected(f'该仓库的正式技术审核为 {scoring.score:g} 分，低于30分。' + scoring.recommendation)
