-- Initial DevAgent business schema. Immutable after application.
-- UUID defaults are application-side; no extensions or educational objects.

CREATE TABLE public.users (
	id UUID NOT NULL, 
	username VARCHAR(64) NOT NULL, 
	password_hash VARCHAR(255) NOT NULL, 
	is_active BOOLEAN DEFAULT true NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_users_username UNIQUE (username)
);

CREATE TABLE public.repositories (
	id UUID NOT NULL, 
	owner_id UUID NOT NULL, 
	alias VARCHAR(80) NOT NULL, 
	root_path TEXT NOT NULL, 
	index_status TEXT DEFAULT 'not_indexed' NOT NULL, 
	indexed_commit VARCHAR(64), 
	indexed_at TIMESTAMP WITH TIME ZONE, 
	last_error_code VARCHAR(64), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_repositories_owner_alias UNIQUE (owner_id, alias), 
	CONSTRAINT ck_repositories_index_status CHECK (index_status IN ('not_indexed','indexing','ready','failed')), 
	CONSTRAINT ck_repositories_ready_commit CHECK (index_status <> 'ready' OR (indexed_commit IS NOT NULL AND length(indexed_commit) > 0)), 
	CONSTRAINT fk_repositories_owner FOREIGN KEY(owner_id) REFERENCES public.users (id) ON DELETE RESTRICT
);

CREATE TABLE public.reports (
	id UUID NOT NULL, 
	user_id UUID NOT NULL, 
	repo_id UUID, 
	session_id UUID NOT NULL, 
	task_type TEXT DEFAULT 'auto' NOT NULL, 
	status TEXT DEFAULT 'processing' NOT NULL, 
	input JSONB DEFAULT '{}'::jsonb NOT NULL, 
	result JSONB, 
	error_code VARCHAR(64), 
	error_message TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_reports_task_type CHECK (task_type IN ('auto','code_review','repo_qa','test_gen','bug_locator','clarify','general')), 
	CONSTRAINT ck_reports_status CHECK (status IN ('processing','done','partial','failed','interrupted')), 
	CONSTRAINT ck_reports_finished_at CHECK ((status = 'processing' AND finished_at IS NULL) OR (status <> 'processing' AND finished_at IS NOT NULL)), 
	CONSTRAINT ck_reports_result_required CHECK (status NOT IN ('done','partial') OR result IS NOT NULL), 
	CONSTRAINT ck_reports_error_required CHECK (status NOT IN ('failed','interrupted') OR (error_code IS NOT NULL AND length(trim(error_code)) > 0)), 
	CONSTRAINT ck_reports_input_object CHECK (jsonb_typeof(input) = 'object'), 
	CONSTRAINT ck_reports_result_object CHECK (result IS NULL OR jsonb_typeof(result) = 'object'), 
	CONSTRAINT fk_reports_user FOREIGN KEY(user_id) REFERENCES public.users (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_reports_repository FOREIGN KEY(repo_id) REFERENCES public.repositories (id) ON DELETE RESTRICT
);

CREATE INDEX idx_reports_repo_created ON public.reports (repo_id, created_at DESC);

CREATE INDEX idx_reports_user_created ON public.reports (user_id, created_at DESC);

REVOKE ALL ON TABLE public.users,public.repositories,public.reports FROM PUBLIC;

REVOKE ALL ON TABLE public.users,public.repositories,public.reports FROM devagent_user;

GRANT SELECT ON TABLE public.users TO devagent_user;

GRANT SELECT,INSERT,UPDATE ON TABLE public.repositories,public.reports TO devagent_user;
