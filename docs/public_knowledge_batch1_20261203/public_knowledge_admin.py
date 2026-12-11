"""Explicit administrator operations for the approved existing document collection.

Reuses DevAgent's BGE-M3, BGE-Reranker and hybrid ranking recipe. No Agent wiring,
schema changes, repository registration, broad delete or upsert operations.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import time

from backend.core.public_knowledge import (
    NAMESPACE, COLLECTION, SCALARS, CATEGORIES, PublicChunk, sha, source_db,
    source_records, registered_metadata, scope, connection, retrieve,
)

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / 'data/knowledge_acquisition/batch1_20261203'
STAGING = DATA
CORRECTION = ROOT / 'docs/knowledge_storage_correction_20261203'
QUERIES = [
    ('python_ast','Python AST中NodeVisitor与NodeTransformer有什么区别？','general_dev',['python_ast']),
    ('fastapi','FastAPI如何使用TestClient编写测试，并用pytest运行？','general_dev',['fastapi_testing']),
    ('langchain','LangChain的agent与核心组件是什么？','general_dev',['langchain_overview']),
    ('langgraph','LangGraph的checkpointer如何通过thread_id延续持久化状态？','general_dev',['langgraph_persistence']),
    ('postgres','PostgreSQL事务中的BEGIN COMMIT ROLLBACK和原子性是什么？','general_dev',['postgres_transactions']),
    ('milvus','Milvus混合检索如何融合dense和sparse向量结果？','general_dev',['milvus_hybrid']),
    ('docker','Docker容器安全为什么需要限制capabilities和保护daemon socket？','general_dev',['docker_security']),
    ('git','Git diff的hunk header和加减行如何表示补丁？','general_dev',['git_diff']),
    ('secretflow','SecretFlow中的PYU SPU HEU分别提供哪些计算能力？','secretflow',['secretflow/secretflow']),
    ('spu','SPU RuntimeConfig的protocol field和MPC协议如何配置？','secretflow',['secretflow/spu']),
    ('mpc','Secure multi-party computation MPC在SPU中如何支持秘密分享计算与可配置的安全协议？','secretflow',['secretflow/spu']),
    ('heu','HEU的Paillier同态加密算法有哪些特点？','secretflow',['secretflow/heu']),
    ('psi','PSI private set intersection的RR22 ECDH协议如何使用？','privacy',['secretflow/psi']),
    ('interop','不同隐私计算框架如何通过HandshakeRequest HandshakeResponse协商参数，并使用传输层传输buffer？','interop',['secretflow/interconnection']),
    ('milvus_index','Milvus 中向量索引的参数如何影响检索性能？','general_dev',['milvus_hybrid']),
    ('he','Microsoft SEAL的BFV与CKKS同态加密方案适合什么计算？','privacy',['microsoft/SEAL']),
    ('kuscia','Kuscia Job的任务创建、查询和状态RPC接口如何定义？','secretflow',['proto/api/v1alpha1/kusciaapi/job.proto']),
]


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))

def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, default=float), encoding='utf-8')


def version_identity(source):
    return sha((source['version']+'\n'+str(source.get('commit'))+'\n'+source['content_sha256']).encode())








def register_sources():
    """One-time metadata backfill; never embeds, inserts or flushes Milvus."""
    from sqlalchemy import text
    p,_ = prepared()
    client = connection()
    try:
        actual = client.query(COLLECTION,filter=scope(),output_fields=SCALARS,
                              limit=16384,consistency_level='Strong')
    finally:
        client.close()
    by_id = {r['id']:r for r in actual}
    if not {c['id'] for c in p['chunks']}.issubset(by_id):
        raise ValueError('Staged chunks missing in Milvus; stopped before source registration.')
    for chunk in p['chunks']:
        if chunk['id'] not in by_id or any(by_id[chunk['id']][k] != chunk[k] for k in SCALARS):
            raise ValueError('Milvus/staging mismatch; no source registration.')
    inserted = reused = 0
    with source_db() as engine, engine.begin() as db:
        for source in p['documents']:
            chunks = [{k:v for k,v in c.items() if k != 'content'}
                      for c in p['chunks'] if c['document_id']==source['document_id']]
            meta = {k:v for k,v in source.items()
                    if k not in ('document_id','content_sha256','source_url','source_kind',
                                 'title','category','version','commit','retrieved_at','state')}
            meta.update(chunks=chunks, snapshot_policy=(
                'retain_reviewed_excerpt' if source['source_kind']=='reviewed_local_technical_excerpt'
                else 'retain_processed_version' if source['source_kind']=='official_website'
                else 'refetch_fixed_commit'), parser_version='batch1-compatible-v1')
            params = dict(namespace=NAMESPACE,document_id=source['document_id'],
                version_id=version_identity(source),source_kind=source['source_kind'],
                source_url=source['source_url'],category=source['category'],title=source['title'],
                version=source['version'],commit_sha=source.get('commit'),
                content_sha256=source['content_sha256'],collection_name=COLLECTION,
                collection_status='indexed',metadata=json.dumps(meta,ensure_ascii=False),
                last_collected_at=source.get('retrieved_at'))
            result=db.execute(text('''INSERT INTO public.knowledge_sources
                (namespace,document_id,version_id,source_kind,source_url,category,title,version,
                 commit_sha,content_sha256,collection_name,collection_status,metadata,last_collected_at)
                VALUES (:namespace,:document_id,:version_id,:source_kind,:source_url,:category,
                 :title,:version,:commit_sha,:content_sha256,:collection_name,:collection_status,
                 CAST(:metadata AS jsonb),CAST(:last_collected_at AS timestamptz))
                ON CONFLICT (namespace,document_id,version_id) DO NOTHING'''),params)
            if result.rowcount:
                inserted+=1
            else:
                old=db.execute(text('SELECT * FROM public.knowledge_sources WHERE '
                    'namespace=:namespace AND document_id=:document_id AND version_id=:version_id'),params).mappings().one()
                immutable=('source_kind','source_url','category','title','version','commit_sha',
                           'content_sha256','collection_name')
                if any(old[k]!=params[k] for k in immutable) or old['metadata']['chunks']!=chunks:
                    raise ValueError('Existing source version differs; transaction rolled back.')
                reused+=1
    receipt={'inserted':inserted,'reused':reused,'documents':len(p['documents']),
             'chunks':len(p['chunks']),'milvus_writes':0}
    save(CORRECTION/('registration_'+datetime.now(timezone.utc).strftime('%H%M%S%f')+'.json'),receipt)
    print(json.dumps(receipt))


def record_fetch(record, result):
    from sqlalchemy import text
    with source_db() as engine, engine.begin() as db:
        db.execute(text('''UPDATE public.knowledge_sources SET
            metadata=jsonb_set(metadata,'{last_fetch}',CAST(:result AS jsonb)),
            last_collected_at=CASE WHEN :same_remote_version THEN CAST(:checked_at AS timestamptz)
                                   ELSE last_collected_at END,updated_at=now()
            WHERE namespace=:namespace AND document_id=:document_id AND version_id=:version_id'''),
            {**{k:record[k] for k in ('namespace','document_id','version_id')},
             'result':json.dumps(result,ensure_ascii=False),
             'same_remote_version':result['status']=='unchanged' and result.get('fetched_url') is not None,
             'checked_at':result['checked_at']})

def prepared():
    path=STAGING/'prepared.json';p=read(path)
    if p['namespace']!=NAMESPACE or p['collection']!=COLLECTION:
        raise ValueError('Foreign collection or namespace.')
    assert len({c['id'] for c in p['chunks']})==len(p['chunks'])
    for c in p['chunks']:
        assert c['tenant_id']==NAMESPACE
        assert c['course_id']==p['category_groups'][c['category']]
        assert sha(c['content'].encode())==c['content_hash']
        assert sha((NAMESPACE+'\n'+c['document_id']+'\n'+str(c['start_line'])+'\n'+c['content_hash']).encode())==c['id']
        assert len(c['content'].encode())<=3500 and len(c['source_name'].encode())<=256
        assert len(c['version'].encode())<=32 and c['chunk_type'] in ('text','code')
    return p,sha(path.read_bytes())



def vectors_valid(dense,sparse):
    assert len(dense)==1024 and all(math.isfinite(float(v)) for v in dense)
    assert sparse and all(int(k)>=0 and math.isfinite(float(v)) and float(v)>0 for k,v in sparse.items())

def embed():
    p,fingerprint=prepared();directory=STAGING/'vectors';directory.mkdir(exist_ok=True)
    from backend.core.bge_runtime import BGEMEmbedder
    from backend.core.knowledge_base import release_models
    from backend.config import get_settings
    started=time.perf_counter();generated=reused=0;embedder=None
    print('Loading original BGE-M3 for document/query encoding',flush=True)
    try:
        for start in range(0,len(p['chunks']),2):
            target=directory/f'batch_{start//2:04d}.json';batch=p['chunks'][start:start+2]
            if target.exists():
                previous=read(target)
                if previous['prepared_sha256']!=fingerprint or [r['id'] for r in previous['rows']]!=[c['id'] for c in batch]:
                    raise ValueError('Existing vector shard belongs to a different staged input; do not overwrite.')
                reused+=len(batch);continue
            embedder=embedder or BGEMEmbedder.get_instance()
            dense,sparse=embedder.encode([c['content'] for c in batch],batch_size=1)
            rows=[]
            for c,d,s in zip(batch,dense,sparse):
                vectors_valid(d,s);rows.append({'id':c['id'],'dense':d,'sparse':[[int(k),float(v)] for k,v in s.items()]})
            save(target,{'prepared_sha256':fingerprint,'rows':rows})
            generated+=len(rows)
            if start%20==0:print('Embedded',start+len(batch),'/',len(p['chunks']),flush=True)
        queries=[]
        for key,question,category,expect in QUERIES:
            embedder=embedder or BGEMEmbedder.get_instance();d,s=embedder.encode_query(question);vectors_valid(d,s)
            queries.append({'key':key,'question':question,'category':category,'expected_source_fragments':expect,'dense':d,'sparse':[[int(k),float(v)] for k,v in s.items()]})
        save(directory/'queries.json',{'prepared_sha256':fingerprint,'queries':queries})
        save(directory/'complete.json',{'prepared_sha256':fingerprint,'documents':len(p['documents']),'chunks':len(p['chunks']),
            'newly_encoded':generated,'reused_vector_rows':reused,'query_count':len(queries),
            'embedding_model':str(get_settings().bge_m3_model_path),'dense_dimension':1024,
            'seconds':round(time.perf_counter()-started,3),'completed_at':datetime.now(timezone.utc).isoformat()})
    finally:
        embedder=None;release_models()
    print('Embedding complete',generated,reused,flush=True)

def encoded():
    p,fingerprint=prepared();directory=STAGING/'vectors';complete=read(directory/'complete.json')
    assert complete['prepared_sha256']==fingerprint
    values={}
    for path in sorted(directory.glob('batch_*.json')):
        batch=read(path);assert batch['prepared_sha256']==fingerprint
        for r in batch['rows']:
            assert r['id'] not in values
            sparse={int(k):float(v) for k,v in r['sparse']};vectors_valid(r['dense'],sparse)
            values[r['id']]=(r['dense'],sparse)
    assert set(values)=={c['id'] for c in p['chunks']}
    return p,values

def row(c,vector):
    d,s=vector
    return {**{k:c[k] for k in SCALARS},'embedding':d,'sparse_embedding':s}

def snapshot(client,name,filter=''):
    fields=[f['name'] for f in client.describe_collection(name)['fields'] if f['name'] not in ('embedding','sparse_embedding')]
    rows=client.query(name,filter=filter,output_fields=fields,limit=16384,consistency_level='Strong')
    return sha(json.dumps(sorted(rows,key=lambda x:x['id']),sort_keys=True,ensure_ascii=False,default=float).encode()),len(rows)

def import_data():
    p,v=encoded();client=connection();receipt={'namespace':NAMESPACE,'collection':COLLECTION,'inserted':0,'reused':0,'upsert_used':False,'schema_changed':False}
    try:
        schema=client.describe_collection(COLLECTION)
        assert set(SCALARS+['embedding','sparse_embedding'])=={f['name'] for f in schema['fields']}
        before_code=snapshot(client,'devagent_code');before_other=snapshot(client,COLLECTION,'tenant_id != '+json.dumps(NAMESPACE))
        planned=[row(c,v[c['id']]) for c in p['chunks']]
        # PKs are global to the Collection. Check globally before namespace-local insert.
        pending=[]
        for start in range(0,len(planned),64):
            part=planned[start:start+64];ids=[c['id'] for c in part]
            existing=client.query(COLLECTION,filter='id in '+json.dumps(ids),output_fields=SCALARS,limit=100,consistency_level='Strong')
            byid={r['id']:r for r in existing}
            for expected in part:
                old=byid.get(expected['id'])
                if old:
                    if any(old[k]!=expected[k] for k in SCALARS):raise ValueError('Existing PK differs; refusing overwrite.')
                    receipt['reused']+=1
                else:pending.append(expected)
        for start in range(0,len(pending),16):
            batch=pending[start:start+16];client.insert(COLLECTION,data=batch,timeout=60);receipt['inserted']+=len(batch)
            print('Inserted',receipt['inserted'],'/',len(pending),flush=True)
        client._get_connection().flush([COLLECTION],timeout=60)
        actual=client.query(COLLECTION,filter=scope(),output_fields=['*'],limit=16384,consistency_level='Strong')
        byid={r['id']:r for r in actual}
        assert len(byid)==len(actual) and all(c['id'] in byid for c in planned)
        for expected in planned:
            got=byid[expected['id']]
            assert all(got[k]==expected[k] for k in SCALARS)
            assert all(abs(float(a)-float(b))<=1e-6 for a,b in zip(got['embedding'],expected['embedding']))
            assert {int(k):round(float(x),6) for k,x in got['sparse_embedding'].items()}=={int(k):round(float(x),6) for k,x in expected['sparse_embedding'].items()}
        assert snapshot(client,'devagent_code')==before_code
        assert snapshot(client,COLLECTION,'tenant_id != '+json.dumps(NAMESPACE))==before_other
        assert client.describe_collection(COLLECTION)['fields']==schema['fields']
        receipt.update(active_namespace_count=len(actual),planned_rows_verified=len(planned),
            protected_repository_count=before_code[1],repository_snapshot=before_code[0],other_namespaces_preserved=True,
            by_category={k:{'documents':sum(d['category']==k and d['state']=='chunked' for d in p['documents']),
                'chunks':sum(c['category']==k for c in p['chunks']), 'vectors':sum(c['category']==k for c in p['chunks'])} for k in p['categories']},
            status='passed',finished_at=datetime.now(timezone.utc).isoformat())
    except BaseException as exc:
        receipt.update(status='failed',error_type=type(exc).__name__)
        raise
    finally:
        save(STAGING/'audit/import_receipt.json',receipt);client.close()
    print(json.dumps(receipt,ensure_ascii=False,indent=2))



def verify(question=None,category=None):
    meta=registered_metadata()
    # Encode only questions: no document re-embedding and no staging-file dependency.
    from backend.core.bge_runtime import BGEMEmbedder
    from backend.core.knowledge_base import release_models
    selected=[('ad_hoc',question,category,[])] if question else QUERIES
    queries=[]
    try:
        embedder=BGEMEmbedder.get_instance()
        for key,q,cat,expected in selected:
            d,s=embedder.encode_query(q)
            queries.append(dict(key=key,question=q,category=cat,expected_source_fragments=expected,
                                dense=d,sparse=list(s.items())))
    finally:
        embedder=None;release_models()
    client=connection();records=[]
    from backend.core.reranker import BGEReranker
    try:
        for query in queries:
            candidates,expression=retrieve(client,query,meta,category)
            ranked,score=BGEReranker.get_instance().rerank_with_confidence(query['question'],candidates,top_k=5,batch_size=1)
            top=[{'id':r.chunk.id,'score':r.score,'prefix_windowed':r.prefix_windowed,
                  'source_url':meta[r.chunk.id]['source_url'],'category':meta[r.chunk.id]['category'],
                  'document_id':meta[r.chunk.id]['document_id'],'version_id':meta[r.chunk.id]['version_id'],
                  'version':meta[r.chunk.id]['version'],'namespace':NAMESPACE,
                  'file_path':meta[r.chunk.id]['file_path'],'start_line':meta[r.chunk.id]['start_line'],
                  'end_line':meta[r.chunk.id]['end_line'],'content':r.chunk.content} for r in ranked]
            match=not query['expected_source_fragments'] or any(any(fragment in h['source_url'] or fragment in h['file_path'] for fragment in query['expected_source_fragments']) for h in top)
            records.append({'key':query['key'],'question':query['question'],'filter':expression,'candidates':len(candidates),
                'top_score':score,'expected_source_in_top5':match,'top5':top})
            print(query['key'],'expected_source_in_top5=',match,'top_score=',score,flush=True)
        # Unknown categories cannot relax the trusted namespace restriction.
        try:scope('tenant_default')
        except ValueError:category_guard=True
        else:category_guard=False
        output=CORRECTION/('search_' if question else 'retrieval_')
        output=output.with_name(output.name+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.json')
        save(output,{'namespace':NAMESPACE,'model':'Original BGE-M3 + original BGE-Reranker-v2-m3',
            'queries':records,'source_hits':sum(r['expected_source_in_top5'] for r in records),
            'query_count':len(records),'category_guard_passed':category_guard,
            'all_filters_namespaced':all('tenant_id == "devagent_public_v1"' in r['filter'] for r in records),
            'agent_execution_included':False})
    finally:
        client.close()
        from backend.core.knowledge_base import release_models
        release_models()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['register','embed','import','verify','search'])
    parser.add_argument('--question');parser.add_argument('--category',action='append',choices=CATEGORIES,
        help='Explicit category restriction; repeat to include multiple primary categories (no automatic widening)')
    parser.add_argument('--staging-dir',type=Path,help='Explicit disposable prepared/vector workspace for embed/import')
    args=parser.parse_args()
    if args.staging_dir:
        STAGING=args.staging_dir.resolve()
        if not STAGING.is_relative_to((ROOT/'data').resolve()):parser.error('staging directory must be inside project data')
    if args.command=='register':register_sources()
    elif args.command=='embed':embed()
    elif args.command=='import':import_data()
    elif args.command=='verify':verify()
    elif args.question:verify(args.question,args.category)
    else:parser.error('search requires --question')
