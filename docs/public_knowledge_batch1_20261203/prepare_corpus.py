"""Database-directed bounded refetch and recovery; never writes Milvus."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import runpy
import tempfile
from urllib.parse import urlparse, urljoin
from uuid import NAMESPACE_URL, uuid5

import httpx
from lxml import html
from backend.core.code_loader import chunk_markdown

ROOT = Path(__file__).resolve().parents[2]
AUDIT = Path(__file__).resolve().parent
DATA = ROOT / 'data/knowledge_acquisition/batch1_20261203'
NAMESPACE = 'devagent_public_v1'
CATEGORIES = {'general_dev': '通用研发技术', 'privacy': '隐私计算', 'secretflow': 'SecretFlow技术体系', 'interop': '异构互通', 'internship': '实习研究资料'}
GROUPS = {k: str(uuid5(NAMESPACE_URL, 'devagent-public-category:' + k)) for k in CATEGORIES}
def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()

def readable(element):
    tag = str(element.tag).lower()
    if tag in ('script','style','nav','aside','header','footer','form','svg','button','input'):
        return ''
    if tag == 'pre':
        return '\n```\n' + element.text_content().strip() + '\n```\n'
    if tag in ('h1','h2','h3','h4','h5','h6'):
        return '\n' + '#' * int(tag[1]) + ' ' + element.text_content().strip() + '\n'
    content = (element.text or '') + ''.join(readable(child) + (child.tail or '') for child in element)
    if tag in ('p','li','div','section','article','main','dl','dt','dd','table','tr'):
        return '\n' + content.strip() + '\n'
    return content

def windows(text):
    lines=text.split('\n')
    for start,end,symbol in chunk_markdown(text):
        index=start
        while index<=end:
            if len(lines[index-1].encode())>3500:
                from backend.core.code_loader import _byte_pieces
                for piece in _byte_pieces(lines[index-1],3500):
                    if piece.strip():yield index,index,symbol,piece
                index+=1;continue
            stop=min(index+79,end)
            while len('\n'.join(lines[index-1:stop]).encode())>3500:stop-=1
            content='\n'.join(lines[index-1:stop])
            if content.strip():yield index,stop,symbol,content
            if stop==end:break
            index=max(index+1,stop-9)


def parse_official(content, source):
    tree=html.fromstring(content)
    anchors=source['metadata'].get('selected_scope',[])
    if anchors and anchors!=['main article']:
        elements=[]
        for anchor in anchors:
            nodes=tree.xpath('//*[@id=$key]',key=anchor)
            if not nodes:raise ValueError('Requested API section missing: '+anchor)
            node=nodes[0]
            if anchor=='TUTORIAL-TRANSACTIONS':
                elements.append(node)
            elif source['source_url'].startswith('https://git-scm.com/'):
                elements.append(node.getparent())
            else:
                parent=node.xpath('ancestor-or-self::dl[1]')
                elements.append(parent[0] if parent else node.getparent())
    else:
        elements=(tree.xpath('//article') or tree.xpath('//main') or tree.xpath('//*[@role="main"]')
                  or tree.xpath('//*[@id="docContent" or @id="main-content" or @id="content" or @id="documentation"]'))[:1]
        if not elements:raise ValueError('No bounded main article; refusing whole-page indexing.')
    text='\n\n'.join(readable(e) for e in elements)
    # The two manually recovered first-batch pages retained readable() whitespace.
    if 'TUTORIAL-TRANSACTIONS' not in anchors and not source['source_url'].startswith('https://git-scm.com/'):
        text=re.sub(r'\n[ \t]+\n','\n\n',text)
        text=re.sub(r'\n{3,}','\n\n',text)
    text=text.strip()
    if len(text)<150:raise ValueError('Parsed article too small.')
    return '# '+source['title']+'\n\n'+text+'\n'


ALLOWED_HOSTS={'docs.python.org','fastapi.tiangolo.com','docs.langchain.com',
               'www.postgresql.org','milvus.io','docs.docker.com','git-scm.com',
               'raw.githubusercontent.com'}


def fetch_url(source):
    if source['source_kind']=='official_github':
        repository=source['metadata']['repository_url']
        commit=source['commit_sha'];path=source['metadata']['path']
        if (not re.fullmatch(r'https://github.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository)
            or not re.fullmatch(r'[0-9a-f]{40}',commit or '')
            or path.startswith(('/','\\')) or '..' in path.replace('\\','/').split('/')
            or '?' in path or '#' in path or '\\' in path
            or source['source_url']!=repository+'/blob/'+commit+'/'+path):
            raise ValueError('Invalid pinned official GitHub source.')
        return repository.replace('https://github.com/','https://raw.githubusercontent.com/')+'/'+commit+'/'+path
    return source['source_url']


def checked_download(client, url):
    for _ in range(5):
        parsed=urlparse(url)
        if (parsed.scheme!='https' or parsed.hostname not in ALLOWED_HOSTS
            or parsed.username or parsed.password or parsed.port not in (None,443)):
            raise ValueError('Unapproved public-document URL or redirect.')
        with client.stream('GET',url,follow_redirects=False) as response:
            if response.is_redirect:
                url=urljoin(url,response.headers['location']);continue
            response.raise_for_status()
            body=bytearray()
            for piece in response.iter_bytes():
                body.extend(piece)
                if len(body)>4*1024*1024:raise ValueError('Source exceeds bounded download size.')
            return bytes(body),url
    raise ValueError('Too many source redirects.')


def local_snapshot(source):
    meta=source['metadata']
    path=(ROOT/meta['local_path']).resolve()
    if not path.is_relative_to(DATA.resolve()) or path.is_symlink():
        raise ValueError('Snapshot outside the approved batch directory.')
    content=path.read_text(encoding='utf-8')
    if digest(content)!=source['content_sha256']:raise ValueError('Snapshot hash mismatch.')
    for origin in meta.get('origin_files',[]):
        original=(ROOT/origin['path']).resolve()
        if not original.is_relative_to((ROOT/'实习_报告').resolve()):
            raise ValueError('Original internship path outside its directory.')
        if hashlib.sha256(original.read_bytes()).hexdigest()!=origin['sha256']:
            raise ValueError('Original internship material changed.')
    return content


def get_content(source, client, *, recovery=False):
    if source['source_kind']=='reviewed_local_technical_excerpt' or (
        recovery and source['source_kind']=='official_website'):
        return local_snapshot(source),None
    # Temporary files exist only for the duration of one bounded source operation.
    temporary=DATA/'temporary';temporary.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fetch_',dir=temporary) as directory:
        raw,url=checked_download(client,fetch_url(source))
        if source['source_kind']=='official_website':
            if '/langchain/' in source['source_url'] and '/langchain/' not in url:
                raise ValueError('Redirect changed the requested LangChain product.')
            content=parse_official(raw,source)
        else:
            # Original GitHub collection wrote one extra final newline after decoding.
            content=raw.decode('utf-8').replace('\r\n','\n').replace('\r','\n')+'\n'
        Path(directory,'processed.txt').write_text(content,encoding='utf-8')
        return content,url


def check_recovered_chunks(source, content):
    if digest(content)!=source['content_sha256']:
        raise ValueError('Recovered content differs from the registered version.')
    generated={digest(NAMESPACE+'\n'+source['document_id']+'\n'+str(start)+'\n'+digest(text)):
               (start,end,heading,digest(text)) for start,end,heading,text in windows(content)}
    for chunk in source['metadata']['chunks']:
        if generated.get(chunk['id'])!=(chunk['start_line'],chunk['end_line'],chunk['heading'],chunk['content_hash']):
            raise ValueError('Recovered chunk identity/position mismatch.')
    return len(source['metadata']['chunks'])


def recovered_payload(records, contents):
    documents=[];chunks=[]
    for source in records:
        content=contents[source['document_id'],source['version_id']]
        check_recovered_chunks(source,content)
        generated={digest(NAMESPACE+'\n'+source['document_id']+'\n'+str(start)+'\n'+digest(text)):text
                   for start,_,_,text in windows(content)}
        meta=source['metadata']
        documents.append({**{k:v for k,v in meta.items() if k not in ('chunks','last_fetch')},
            **{k:source[k] for k in ('document_id','source_url','source_kind','category','title','version','content_sha256')},
            'commit':source['commit_sha'],'version_id':source['version_id'],'state':'chunked'})
        chunks.extend({**chunk,'content':generated[chunk['id']]} for chunk in meta['chunks'])
    return dict(namespace=NAMESPACE,collection='knowledge_domain',categories=CATEGORIES,
                category_groups=GROUPS,documents=documents,chunks=chunks,duplicate_chunks=[],milvus_writes=0)


def run_sources(recovery=False, stage_dir=None):
    admin=runpy.run_path(str(AUDIT/'public_knowledge_admin.py'))
    records=admin['source_records']();results=[];contents={}
    with httpx.Client(timeout=30,headers={'User-Agent':'DevAgent-Local-Knowledge-Research/1.0'}) as client:
        for source in records:
            result={k:source[k] for k in ('namespace','document_id','version_id','source_url','version')}
            result['checked_at']=datetime.now(timezone.utc).isoformat()
            try:
                content,url=get_content(source,client,recovery=recovery)
                content_hash=digest(content)
                result.update(status='unchanged' if content_hash==source['content_sha256'] else 'changed',
                              fetched_url=url,content_sha256=content_hash,characters=len(content))
                if result['status']=='unchanged':
                    result['recovered_chunks']=check_recovered_chunks(source,content)
                    if stage_dir is not None:contents[source['document_id'],source['version_id']]=content
                if recovery and result['status']!='unchanged':
                    raise ValueError('Recovery cannot silently adopt a different source version.')
            except Exception as exc:
                result.update(status='failed',error_type=type(exc).__name__,error=str(exc)[:240])
            # Last fetch is separate from the immutable indexed version and its status.
            if not recovery:admin['record_fetch'](source,result)
            results.append(result)
            print(source['title'],result['status'],flush=True)
    receipt={'operation':'recovery' if recovery else 'refetch','sources':results,
             'counts':dict(Counter(r['status'] for r in results)),
             'recovered_chunks':sum(r.get('recovered_chunks',0) for r in results),
             'milvus_writes':0,'temporary_files_remaining':len(list((DATA/'temporary').glob('fetch_*')))}
    if stage_dir is not None:
        stage_dir=Path(stage_dir).resolve()
        if not stage_dir.is_relative_to((ROOT/'data').resolve()):
            raise ValueError('Staging directory must stay inside project data.')
        if any(r['status']!='unchanged' for r in results):
            raise ValueError('No staging output: source changes/errors require explicit version review.')
        target=stage_dir/'prepared.json'
        if target.exists():raise ValueError('Refusing to overwrite an existing staging file.')
        admin['save'](target,recovered_payload(records,contents))
        receipt['staging_output']=str(target.relative_to(ROOT))
    filename=('recovery_' if recovery else 'refetch_')+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.json'
    admin['save'](admin['CORRECTION']/filename,receipt)
    print(json.dumps({k:v for k,v in receipt.items() if k!='sources'},ensure_ascii=False))
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['refetch','restore','stage'])
    parser.add_argument('--output',type=Path,help='Disposable prepared.json workspace for explicit later rebuild')
    args=parser.parse_args()
    if args.command=='stage' and not args.output:parser.error('stage requires --output')
    result=run_sources(recovery=args.command in ('restore','stage'),stage_dir=args.output)
    if result['counts'].get('failed'):raise SystemExit(1)
