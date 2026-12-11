-- Administrator source registry. Existing business tables and role flags are unchanged.
CREATE TABLE public.knowledge_sources (
    namespace VARCHAR(64) NOT NULL,
    document_id VARCHAR(64) NOT NULL,
    version_id VARCHAR(64) NOT NULL,
    source_kind TEXT NOT NULL,
    source_url TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    version TEXT NOT NULL,
    commit_sha VARCHAR(64),
    content_sha256 VARCHAR(64) NOT NULL,
    collection_name TEXT NOT NULL,
    collection_status TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_collected_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    PRIMARY KEY (namespace, document_id, version_id),
    CONSTRAINT ck_knowledge_source_hashes CHECK (
        document_id ~ '^[0-9a-f]{64}$' AND version_id ~ '^[0-9a-f]{64}$'
        AND content_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_knowledge_source_metadata CHECK (jsonb_typeof(metadata) = 'object'),
    CONSTRAINT ck_knowledge_source_status CHECK (
        collection_status IN ('collected', 'parsed', 'indexed', 'failed'))
);

REVOKE ALL ON TABLE public.knowledge_sources FROM PUBLIC, devagent_user;
GRANT SELECT, INSERT, UPDATE ON TABLE public.knowledge_sources TO devagent_user;
