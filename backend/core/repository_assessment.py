"""Bounded, non-executing technical facts and versioned scope assessment."""
import ast
from collections import Counter,defaultdict
from datetime import datetime
import hashlib
from pathlib import PurePosixPath
import re

from pydantic import Field,model_validator
from typing import Literal
from uuid import UUID
from backend.agents.contracts import CommitSHA,ContentHash,ContractModel,RelativePath
from backend.core.repo_errors import RepositoryError
from backend.core.repository_scoring import FileObservation,ScopeScoring,score_repository

LANGUAGES={'.py':'Python','.js':'JavaScript','.ts':'TypeScript','.tsx':'TypeScript','.jsx':'JavaScript',
    '.go':'Go','.rs':'Rust','.java':'Java','.c':'C','.cc':'C++','.cpp':'C++','.h':'C/C++','.hpp':'C++',
    '.cs':'C#','.sql':'SQL','.proto':'Protocol Buffers','.sh':'Shell'}
MANIFESTS={'pyproject.toml','setup.cfg','setup.py','package.json','cargo.toml','go.mod','pom.xml','cmakelists.txt','tox.ini'}
TECHNOLOGIES={
    'secretflow':('SecretFlow','secretflow'),'spu':('SPU','privacy'),'heu':('HEU','privacy'),
    'kuscia':('Kuscia','interop'),'fate':('FATE','privacy'),'openfhe':('OpenFHE','privacy'),
    'tenseal':('TenSEAL','privacy'),'pysyft':('PySyft','privacy'),'syft':('PySyft','privacy'),
    'seal':('Microsoft SEAL','privacy'),'phe':('python-paillier','privacy'),
    'mpc':('MPC','privacy'),'psi':('PSI','privacy'),'paillier':('Paillier','privacy'),
    'grpc':('gRPC','interop'),'protobuf':('Protocol Buffers','interop'),
    'fastapi':('FastAPI','general_dev'),'flask':('Flask','general_dev'),
    'sqlalchemy':('SQLAlchemy','general_dev'),'pytest':('pytest','general_dev'),
    'numpy':('NumPy','general_dev'),'pandas':('pandas','general_dev'),
    'torch':('PyTorch','general_dev'),'sklearn':('scikit-learn','general_dev'),
    'react':('React','general_dev'),'vue':('Vue','general_dev')}


class TreeEntry(ContractModel):
    path: RelativePath
    mode: Literal['100644','100755','120000','160000']
    object_id: CommitSHA
    size: int = Field(ge=0)


class TechnicalEvidence(ContractModel):
    id: int = Field(ge=1)
    path: RelativePath
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    content_hash: ContentHash
    technology: str
    direction: str
    basis: Literal['source_import','source_term','manifest_declaration','documentation_mention']
    excerpt: str = Field(max_length=300)


class ModuleFacts(ContractModel):
    path: str
    files: int
    languages: list[str]


class TechnicalAssessment(ContractModel):
    commit: CommitSHA
    evidence_version: Literal['static-facts-v1'] = 'static-facts-v1'
    status: Literal['awaiting_scoring_policy','scored','awaiting_evidence'] = 'awaiting_scoring_policy'
    score: float | None = Field(default=None,ge=0,le=100,allow_inf_nan=False)
    grade: Literal['low','medium','high'] | None = None
    observations: list[FileObservation] = Field(default_factory=list,max_length=24)
    scoring: ScopeScoring | None = None
    technical_directions: list[str]
    stacks: list[str]
    modules: list[ModuleFacts] = Field(max_length=4000)
    related_content: list[str]
    unsupported_or_unknown: list[str]
    evidence: list[TechnicalEvidence] = Field(max_length=60)
    sampled_paths: list[str] = Field(max_length=24)
    sampling_notes: list[str]
    task_scope: dict[str,str]

    @model_validator(mode='after')
    def scoring_consistent(self):
        if self.scoring is None:
            if self.score is not None or self.grade is not None or self.status!='awaiting_scoring_policy':
                raise ValueError('A score requires a versioned evidence assessment.')
        elif (self.score!=self.scoring.score or self.grade!=self.scoring.grade or
              self.status!=('scored' if self.scoring.evidence_status=='sufficient' else 'awaiting_evidence')):
            raise ValueError('Assessment must match its formal scoring result.')
        return self


class GithubSourceMetadata(ContractModel):
    schema_version: Literal[1] = 1
    source_kind: Literal['public_github'] = 'public_github'
    repository_owner: str = Field(min_length=1,max_length=39)
    repository_name: str = Field(min_length=1,max_length=100)
    default_branch: str = Field(min_length=1,max_length=255)
    fetched_commit: CommitSHA
    fetched_at: datetime
    tree: list[TreeEntry] = Field(max_length=4000)
    assessment: TechnicalAssessment

    @model_validator(mode='after')
    def consistent_version(self):
        paths={entry.path for entry in self.tree}
        if (self.assessment.commit!=self.fetched_commit or len(paths)!=len(self.tree)
            or not set(self.assessment.sampled_paths)<=paths or self.fetched_at.tzinfo is None):
            raise ValueError('Snapshot provenance and assessment must refer to one explicit version.')
        return self


class WorkcopyOrigin(ContractModel):
    repository_id: UUID
    source_url: str = Field(max_length=300)
    base_commit: CommitSHA


class WorkcopySave(ContractModel):
    operation_id: UUID
    from_commit: CommitSHA
    to_commit: CommitSHA
    assessment: TechnicalAssessment


class WorkcopyMetadata(ContractModel):
    schema_version: Literal[1] = 1
    source_kind: Literal['user_workcopy'] = 'user_workcopy'
    workspace_id: UUID
    origin: WorkcopyOrigin
    current_commit: CommitSHA
    created_at: datetime
    license_hashes: dict[RelativePath, ContentHash] = Field(min_length=1, max_length=20)
    assessment: TechnicalAssessment | None = None
    pending_save: WorkcopySave | None = None
    last_save: WorkcopySave | None = None

    @model_validator(mode='after')
    def initial_version(self):
        if self.created_at.tzinfo is None:
            raise ValueError('A server timezone is required.')
        if self.current_commit != self.origin.base_commit and (self.last_save is None
                or self.last_save.to_commit != self.current_commit or self.assessment is None):
            raise ValueError('A changed workcopy version requires an actual saved Commit and assessment.')
        if self.assessment and self.assessment.commit != self.current_commit:
            raise ValueError('Assessment must describe the saved version.')
        for save in (self.pending_save, self.last_save):
            if save and save.assessment.commit != save.to_commit:
                raise ValueError('Save evidence must refer to its Commit.')
        if self.pending_save and self.pending_save.from_commit != self.current_commit:
            raise ValueError('Pending save must start at the published Commit.')
        return self


def module_path(path):
    parts=path.split('/')
    return '/'.join(parts[:2]) if len(parts)>2 and parts[0] in ('src','packages','services') else (parts[0] if len(parts)>1 else '<root>')


def sample_candidates(entries):
    buckets=defaultdict(list)
    for item in entries:
        path=item.path;parts=path.lower().split('/');name=parts[-1]
        if item.mode not in ('100644','100755') or item.size>65536:continue
        if any(p in ('.git','.github','.venv','venv','node_modules','data','logs','secrets') or p.startswith('.env') for p in parts):continue
        if name in MANIFESTS or (name.startswith('requirements') and name.endswith(('.txt','.in'))):role='0_manifest'
        elif PurePosixPath(name).suffix in LANGUAGES:role='1_source'
        elif name.startswith('readme') or PurePosixPath(name).suffix in ('.md','.rst','.markdown','.txt'):role='2_document'
        else:continue
        buckets[(role,module_path(path))].append(item)
    for values in buckets.values():values.sort(key=lambda item:item.path)
    # Round-robin across module/role buckets, rather than consuming only one README or source folder.
    selected=[]
    while buckets and len(selected)<24:
        for key in sorted(list(buckets)):
            selected.append(buckets[key].pop(0))
            if not buckets[key]:del buckets[key]
            if len(selected)==24:break
    return selected


def assess_repository(commit,entries,read_blob):
    counts=Counter();modules=defaultdict(list)
    for entry in entries:
        if entry.mode not in ('100644','100755'):continue
        language=LANGUAGES.get(PurePosixPath(entry.path).suffix.lower())
        if language:counts[language]+=1
        modules[module_path(entry.path)].append(entry)
    evidence=[];sampled=[];notes=[];observations=[];total=0
    for entry in sample_candidates(entries):
        if total+entry.size>256*1024:
            notes.append('SAMPLE_BYTES_LIMIT: extra files were not read.');continue
        try:content=read_blob(entry.object_id)
        except RepositoryError as exc:
            if exc.code!='SOURCE_ENCODING':raise
            notes.append('SOURCE_ENCODING_UNSUPPORTED: '+entry.path);continue
        total+=len(content.encode());sampled.append(entry.path)
        if content.startswith('version https://git-lfs.github.com/spec/v1'):
            notes.append('LFS_POINTER_ONLY: '+entry.path);continue
        digest=hashlib.sha256(content.encode()).hexdigest();suffix=PurePosixPath(entry.path).suffix.lower()
        name=PurePosixPath(entry.path).name.lower()
        manifest=name in MANIFESTS or name.startswith('requirements')
        imports={};syntax_ok=None;symbols=0
        if suffix=='.py':
            try:
                parsed=ast.parse(content);syntax_ok=True
                for node in ast.walk(parsed):
                    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):symbols+=1
                    if isinstance(node,ast.Import):
                        for alias in node.names:imports.setdefault(node.lineno,[]).append(alias.name)
                    elif isinstance(node,ast.ImportFrom) and node.module and node.level==0:
                        imports.setdefault(node.lineno,[]).append(node.module)
            except SyntaxError:
                syntax_ok=False;notes.append('PYTHON_PARSE_UNAVAILABLE: '+entry.path)
        observations.append(FileObservation(path=entry.path,content_hash=digest,language=LANGUAGES.get(suffix),
            role='manifest' if manifest else 'source' if suffix in LANGUAGES else 'document',
            lines=len(content.splitlines()) if content.strip() else 0,syntax_ok=syntax_ok,
            imports=sorted({value for values in imports.values() for value in values}),symbols=symbols,
            software_reference=bool(re.search(r'\b(software|source.?code|repository|library|API|implementation|programming|'
                r'python|javascript|typescript|java|rust|golang|git|docker|postgresql|milvus|'
                r'framework|algorithm|decorator|protocol|dependency|pytest)\b|源码|代码|软件|实现|编程|技术',content,re.I))))
        for number,line in enumerate(content.splitlines(),1):
            if len(evidence)==60:break
            for term,(technology,direction) in TECHNOLOGIES.items():
                if not re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])',line,re.I):continue
                if any(value.split('.')[0].lower()==term for value in imports.get(number,[])):basis='source_import'
                elif manifest:basis='manifest_declaration'
                elif suffix in LANGUAGES:
                    if line.lstrip().startswith(('#','//','/*','*')) and not line.lstrip().startswith('#include'):continue
                    basis='source_term'
                else:basis='documentation_mention'
                if any(e.path==entry.path and e.technology==technology for e in evidence):continue
                evidence.append(TechnicalEvidence(id=len(evidence)+1,path=entry.path,start_line=number,end_line=number,
                    content_hash=digest,technology=technology,direction=direction,basis=basis,excerpt=line.strip()[:300]))
                if len(evidence)==60:break
    notes.append('Static evidence signals only; mentions/declarations do not prove implementation or runtime support.')
    if len(sampled)<len(entries):notes.append('Bounded sample, not a complete source audit; absent signals are not proof of absence.')
    explicit=[item for item in evidence if item.basis in ('source_import','manifest_declaration')]
    stacks=sorted(set(counts)|{item.technology for item in explicit})
    directions=sorted({item.direction for item in evidence if item.basis!='documentation_mention'}|({'general_dev'} if counts else set()))
    related=['Language and explicit source/manifest technologies: '+', '.join(stacks)] if stacks else ['Insufficient technical evidence; no automatic refusal.']
    mentions=sorted({item.technology for item in evidence if item.basis in ('source_term','documentation_mention')})
    if mentions:related.append('Unconfirmed source terms/documentation mentions, not established dependencies: '+', '.join(mentions))
    unknown=['No dependencies installed, source executed, index built or professional Agent called.']
    if any(item.mode=='160000' for item in entries):unknown.append('Submodules are listed only; no submodule content was fetched.')
    if any(item.mode=='120000' for item in entries):unknown.append('Symlinks are materialized as text, never followed as source.')
    if any(language!='Python' for language in counts):unknown.append('Non-Python source detected; the existing pytest runner does not validate those languages.')
    scoring=score_repository(entries,observations,evidence,module_path,LANGUAGES,notes)
    return TechnicalAssessment(commit=commit,status='scored' if scoring.evidence_status=='sufficient' else 'awaiting_evidence',
        score=scoring.score,grade=scoring.grade,observations=observations,scoring=scoring,
        technical_directions=directions,stacks=stacks,
        modules=[ModuleFacts(path=key,files=len(values),languages=sorted({LANGUAGES[PurePosixPath(v.path).suffix.lower()] for v in values if PurePosixPath(v.path).suffix.lower() in LANGUAGES})) for key,values in sorted(modules.items())],
        related_content=related,
        unsupported_or_unknown=unknown,evidence=evidence,sampled_paths=sampled,sampling_notes=list(dict.fromkeys(notes)),
        task_scope={
            'code_review':'Requires an actual Diff; intake does not execute review.',
            'repo_qa':'Current Agent requires a ready repository index; intake does not create one.',
            'test_gen':'Python source present; fixed python311-basic dependencies still require verification.' if 'Python' in counts else 'No Python target established; execution support not demonstrated.',
            'bug_locator':'Requires actual logs/traceback and source/version evidence; intake does not execute diagnosis.'})
