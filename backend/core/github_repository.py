"""Anonymous, bounded GitHub HTTPS snapshots. No GitHub API, credentials or Agent dispatch."""
from datetime import datetime,timezone
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import getproxies
from uuid import UUID,uuid4

import psutil
from pydantic import Field,TypeAdapter,field_validator

from backend.agents.contracts import CommitSHA,ContractModel,RelativePath
from backend.core.repo_access import GitRepository,RepositoryCatalog,_no_links,failure
from backend.core.repository_assessment import GithubSourceMetadata,TreeEntry,assess_repository
from backend.core.test_context import portable_snapshot_path

MAX_CACHE_BYTES=64*1024*1024
MAX_SNAPSHOT_BYTES=32*1024*1024
MAX_ENTRIES=4000


def normalize_github_url(value):
    if (not isinstance(value,str) or len(value)>300 or value!=value.strip()
        or any(ord(c)<33 or ord(c)>126 for c in value) or any(c in value for c in ('\\','%','?','#'))):
        raise ValueError('Use an anonymous public GitHub repository HTTPS URL.')
    parsed=urlsplit(value)
    if parsed.scheme!='https' or parsed.netloc.lower()!='github.com' or parsed.query or parsed.fragment:
        raise ValueError('Only https://github.com/owner/repository is allowed.')
    path=parsed.path[:-1] if parsed.path.endswith('/') else parsed.path
    pieces=path.split('/')
    if len(pieces)!=3 or pieces[0]:raise ValueError('A repository URL, not a page or subdirectory, is required.')
    owner,name=pieces[1:]
    if name.lower().endswith('.git'):name=name[:-4]
    if (not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?',owner)
        or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',name) or name in ('.','..')):
        raise ValueError('Invalid GitHub owner/repository.')
    return 'https://github.com/'+owner.lower()+'/'+name.lower()


class GithubIntakeRequest(ContractModel):
    source_url: str = Field(max_length=300)
    alias: str | None = Field(default=None,min_length=1,max_length=80)

    @field_validator('source_url')
    @classmethod
    def public_url(cls,value):return normalize_github_url(value)

    @field_validator('alias')
    @classmethod
    def clean_alias(cls,value):
        if value is not None and (value!=value.strip() or not value.isprintable()):raise ValueError('Invalid repository alias.')
        return value


def github_address():
    addresses={item[4][0] for item in socket.getaddrinfo('github.com',443,socket.AF_INET,socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast for ip in addresses):
        raise failure('GITHUB_TARGET_DENIED','GitHub DNS did not resolve exclusively to public addresses.')
    return sorted(addresses)[0]


def system_https_proxy():
    """Use only the server's existing network route, never a request-supplied proxy or credentials."""
    value=getproxies().get('https')
    if not value:return None
    parsed=urlsplit(value)
    if (parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password
        or parsed.path not in ('','/') or parsed.query or parsed.fragment):
        raise failure('GITHUB_TARGET_DENIED','The configured HTTPS proxy must be credential-free HTTP(S).')
    try:parsed.port
    except ValueError:raise failure('GITHUB_TARGET_DENIED','Invalid configured HTTPS proxy.') from None
    return value


def stop_process_tree(process):
    try:
        parent=psutil.Process(process.pid)
        children=parent.children(recursive=True)
        for child in reversed(children):
            try:child.kill()
            except psutil.NoSuchProcess:pass
        try:parent.kill()
        except psutil.NoSuchProcess:pass
        psutil.wait_procs([*children,parent],timeout=5)
    except psutil.NoSuchProcess:pass
    process.wait(timeout=5)


class SnapshotGit:
    def __init__(self,root,address,proxy=None):
        self.root=root;self.deadline=time.monotonic()+90
        self.environment={k:v for k,v in os.environ.items() if k.upper() in
            {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','COMSPEC','PATHEXT'}}
        self.environment.update(GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT='0',GIT_ASKPASS='',GCM_INTERACTIVE='never')
        self.command=['git','-c','protocol.allow=never','-c','protocol.https.allow=always',
            '-c','http.followRedirects=false','-c','http.sslVerify=true','-c','http.proxy='+(proxy or ''),
            '-c',f'http.curloptResolve=github.com:443:{address}',
            '-c','credential.helper=','-c','credential.interactive=false','-c','core.askPass=',
            '-c',f'core.hooksPath={root / ".git" / "intake-hooks"}',
            '-c','core.symlinks=false','-c','core.protectNTFS=true','-c','core.protectHFS=true',
            '-c','submodule.recurse=false','-c','maintenance.auto=false','-c','gc.auto=0']

    def run(self,*args,input_data=b'',output_limit=4*1024*1024):
        def cache_bytes():
            total=0
            for path in self.root.rglob('*'):
                try:
                    if path.is_file():total+=path.stat().st_size
                except FileNotFoundError:pass  # Git atomically renames temporary pack files.
            return total
        with tempfile.TemporaryFile() as incoming,tempfile.TemporaryFile() as output,tempfile.TemporaryFile() as errors:
            incoming.write(input_data);incoming.seek(0)
            process=subprocess.Popen([*self.command,*args],cwd=self.root,env=self.environment,
                stdin=incoming,stdout=output,stderr=errors,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
            try:
                while process.poll() is None:
                    if time.monotonic()>self.deadline:
                        raise failure('GITHUB_TIMEOUT','Public snapshot acquisition exceeded 90 seconds.')
                    if os.fstat(output.fileno()).st_size>output_limit or os.fstat(errors.fileno()).st_size>65536:
                        raise failure('GITHUB_LIMIT','Git output exceeded the intake limit.')
                    if cache_bytes()>MAX_CACHE_BYTES:raise failure('GITHUB_LIMIT','Snapshot cache exceeds 64 MiB.')
                    time.sleep(.05)
                if cache_bytes()>MAX_CACHE_BYTES or os.fstat(errors.fileno()).st_size>65536:
                    raise failure('GITHUB_LIMIT','Snapshot cache or Git diagnostics exceeded the limit.')
                output.seek(0);raw=output.read(output_limit+1)
                if len(raw)>output_limit:raise failure('GITHUB_LIMIT','Git output exceeded the intake limit.')
                if process.returncode:
                    errors.seek(0);diagnostic=errors.read(4096).decode('utf-8',errors='replace').lower()
                    reason=('tls_verification' if 'certificate' in diagnostic else
                        'connection' if any(word in diagnostic for word in ('connect','resolve','timed out')) else
                        'anonymous_access' if any(word in diagnostic for word in ('username','authentication','not found')) else 'git_failure')
                    from backend.core.logger import get_logger
                    get_logger(__name__).warning('github_intake.command_failed',operation=args[0] if args else 'command',reason=reason)
                    raise failure('GITHUB_UNAVAILABLE','Anonymous GitHub fetch failed; private, missing, redirecting or unreachable repositories are unsupported.')
                return raw
            finally:
                if process.poll() is None:stop_process_tree(process)


def remove_owned_snapshot(root,owner_directory):
    _no_links(root);_no_links(owner_directory)
    target=root.resolve();parent=owner_directory.resolve()
    if target.parent!=parent or not re.fullmatch(r'[0-9a-f]{32}',target.name):
        raise failure('PATH_DENIED','Refusing to clean an unowned snapshot path.')
    if target.exists():
        for child in target.rglob('*'):_no_links(child)
        def readonly_retry(function,path,error):
            leaf=Path(path);_no_links(leaf)
            if not leaf.resolve().is_relative_to(target) or not isinstance(error[1],PermissionError):raise error[1]
            leaf.chmod(leaf.stat().st_mode|stat.S_IWRITE)
            function(path)
        shutil.rmtree(target,onerror=readonly_retry)


def snapshot_tree(git,commit):
    """Reuse the intake tree/size checks for trusted local registration."""
    entries=[]
    for entry in git.run('ls-tree','-rz','--full-tree',commit).split(b'\0'):
        if not entry:continue
        info,name=entry.split(b'\t',1);mode,kind,oid=info.decode('ascii').split();path=name.decode('utf-8')
        TypeAdapter(RelativePath).validate_python(path);portable_snapshot_path(path)
        if '.git' in path.lower().split('/'):raise failure('PATH_DENIED','Git metadata paths are not source.')
        if len(path.encode())>1024 or mode not in ('100644','100755','120000','160000'):
            raise failure('GITHUB_LIMIT','Unsupported Git tree entry.')
        entries.append(TreeEntry(path=path,mode=mode,object_id=oid,size=0))
        if len(entries)>MAX_ENTRIES:raise failure('GITHUB_LIMIT','Snapshot exceeds 4000 tree entries.')
    blob_ids=list(dict.fromkeys(e.object_id for e in entries if e.mode!='160000'))
    sizes={}
    blob_info=git.run('cat-file','--batch-check',input_data=('\n'.join(blob_ids)+'\n').encode()) if blob_ids else b''
    for line in blob_info.decode().splitlines():
        oid,kind,size=line.split()
        if kind!='blob':raise failure('GITHUB_UNAVAILABLE','Missing snapshot blob.')
        sizes[oid]=int(size)
    for entry in entries:
        if entry.mode!='160000':entry.size=sizes[entry.object_id]
    if sum(e.size for e in entries)>MAX_SNAPSHOT_BYTES or any(e.size>4*1024*1024 for e in entries):
        raise failure('GITHUB_LIMIT','Snapshot exceeds 32 MiB or an individual file exceeds 4 MiB.')
    return entries


def inspect_local_snapshot(settings,root,url,commit):
    """No CLI-supplied audit JSON: inspect fixed Git blobs and the actual upstream branch."""
    url=normalize_github_url(url)
    commit=TypeAdapter(CommitSHA).validate_python(commit)
    snapshot=GitRepository(Path(root),settings.repo_allowed_roots)
    if snapshot.clean_head()!=commit:
        raise failure('GITHUB_COMMIT_MISMATCH','Registration must use the exact clean local HEAD.')
    git=SnapshotGit(snapshot.root,github_address(),proxy=system_https_proxy())
    advertised=git.run('ls-remote','--symref','--',url,'HEAD',output_limit=4096).decode('utf-8')
    branches=[line[len('ref: refs/heads/'): -len('\tHEAD')] for line in advertised.splitlines()
              if line.startswith('ref: refs/heads/') and line.endswith('\tHEAD')]
    if len(branches)!=1 or not branches[0] or len(branches[0])>255:
        raise failure('GITHUB_UNAVAILABLE','An upstream default branch is required; no branch is guessed.')
    entries=snapshot_tree(git,commit)
    assessment=assess_repository(commit,entries,snapshot.read_blob)
    assessment.sampling_notes.append('Trusted local snapshot inspected at registration; fetched_at is inspection time, not an upstream release date.')
    snapshot.ensure_unchanged(commit)
    owner,name=urlsplit(url).path.strip('/').split('/')
    return GithubSourceMetadata(repository_owner=owner,repository_name=name,default_branch=branches[0],
        fetched_commit=commit,fetched_at=datetime.now(timezone.utc),tree=entries,assessment=assessment)


def acquire_snapshot(settings,user_id,url):
    user_id=UUID(str(user_id))
    url=normalize_github_url(url)
    address=github_address();proxy=system_https_proxy()
    base=Path(settings.repo_allowed_roots[0]);_no_links(base)
    owner_directory=base/'intake'/str(user_id);_no_links(owner_directory)
    root=owner_directory/uuid4().hex;root.mkdir(parents=True,exist_ok=False)
    git=SnapshotGit(root,address,proxy=proxy)
    try:
        advertised=git.run('ls-remote','--symref','--',url,'HEAD',output_limit=4096).decode('utf-8')
        branch=[];commits=[]
        for line in advertised.splitlines():
            if line.startswith('ref: refs/heads/') and line.endswith('\tHEAD'):branch.append(line[len('ref: refs/heads/'): -len('\tHEAD')])
            elif line.endswith('\tHEAD'):commits.append(TypeAdapter(CommitSHA).validate_python(line.split('\t')[0]))
        if len(branch)!=1 or len(commits)!=1 or not branch[0] or len(branch[0])>255:
            raise failure('GITHUB_UNAVAILABLE','A nonempty default branch and fixed HEAD are required.')
        commit=commits[0]
        git.run('init','--quiet','--template=',str(root))
        git.run('config','--local','core.symlinks','false')
        git.run('fetch','--quiet','--no-tags','--no-recurse-submodules','--depth=1',url,commit)
        fetched=git.run('rev-parse','--verify','FETCH_HEAD^{commit}',output_limit=256).decode().strip()
        if fetched!=commit:raise failure('GITHUB_COMMIT_MISMATCH','Fetched commit differs from advertised HEAD.')
        entries=snapshot_tree(git,commit)
        git.run('checkout','--quiet','--detach','--force',commit,'--')
        snapshot=GitRepository(root,settings.repo_allowed_roots)
        if snapshot.clean_head()!=commit:raise failure('GITHUB_COMMIT_MISMATCH','Snapshot HEAD changed.')
        assessment=assess_repository(commit,entries,snapshot.read_blob)
        owner,name=urlsplit(url).path.strip('/').split('/')
        metadata=GithubSourceMetadata(repository_owner=owner,repository_name=name,default_branch=branch[0],
            fetched_commit=commit,fetched_at=datetime.now(timezone.utc),tree=entries,assessment=assessment)
        return root,metadata
    except BaseException:
        remove_owned_snapshot(root,owner_directory)
        raise


def intake_repository(settings,user_id,request):
    catalog=RepositoryCatalog(settings)
    root=None
    try:
        # Reject a stale identity before any network work; Catalog rechecks at registration.
        from sqlalchemy import select
        from backend.db.models import User
        with catalog.engine.connect() as db:
            if db.scalar(select(User.id).where(User.id==user_id,User.is_active.is_(True))) is None:
                raise failure('USER_NOT_INITIALIZED','Current active user is unavailable.')
        root,metadata=acquire_snapshot(settings,user_id,request.source_url)
        alias=request.alias or metadata.repository_name[:60]+'-'+metadata.fetched_commit[:8]
        identity=catalog.register(root,alias,user_id,source_url=request.source_url,
            source_metadata=metadata.model_dump(mode='json'))
        return {'id':str(identity),'alias':alias,'index_status':'not_indexed','indexed_commit':None,
            'source_url':normalize_github_url(request.source_url),'source_metadata':metadata.model_dump(mode='json')}
    except BaseException:
        if root is not None:
            # A lost commit acknowledgement is not proof of rollback. Never delete a registered cache.
            from backend.db.models import Repository
            from backend.core.logger import get_logger
            try:
                with catalog.engine.connect() as db:
                    retained=db.scalar(select(Repository.id).where(Repository.owner_id==user_id,
                        Repository.root_path==str(root.resolve()))) is not None
                if not retained:remove_owned_snapshot(root,root.parent)
            except Exception:
                get_logger(__name__).warning('github_intake.cache_retained',reason='registration_outcome_unconfirmed')
        raise
    finally:catalog.close()
