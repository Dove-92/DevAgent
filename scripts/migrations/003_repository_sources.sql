-- Approved additive provenance only. Existing rows and application privileges remain intact.
ALTER TABLE public.repositories
    ADD COLUMN source_url TEXT,
    ADD COLUMN source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD CONSTRAINT ck_repositories_source_metadata
        CHECK (jsonb_typeof(source_metadata) = 'object');
