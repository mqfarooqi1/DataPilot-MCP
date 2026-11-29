-- Run as the owner of a disposable PostgreSQL test database.
CREATE ROLE datapilot_ci_reader LOGIN PASSWORD 'datapilot-ci-reader';
CREATE TABLE public.datapilot_ci_items (
    id integer PRIMARY KEY,
    label text NOT NULL
);
INSERT INTO public.datapilot_ci_items VALUES (1, 'plain'), (2, 'O''Brien');
GRANT USAGE ON SCHEMA public TO datapilot_ci_reader;
GRANT SELECT ON public.datapilot_ci_items TO datapilot_ci_reader;
