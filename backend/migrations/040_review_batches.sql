-- Every review ticket pins exactly one immutable evidence batch.  A late
-- announcement import and a review submission may overlap; the ticket sees a
-- complete batch, never a half-written table.  When the live corpus is too
-- thin to score, the ticket re-pins the newest complete batch as a derived
-- ('previous') batch, so every ticket still has exactly one auditable basis.
CREATE TABLE review_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event text NOT NULL REFERENCES banquet_events(code),
    basis_sha256 text NOT NULL,
    sample_counts jsonb NOT NULL,
    sample_size integer NOT NULL CHECK (sample_size >= 0),
    derivation text NOT NULL CHECK (derivation IN ('current', 'previous')),
    inherited_batch bigint REFERENCES review_batches(id),
    evidence jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((derivation = 'previous') = (inherited_batch IS NOT NULL)),
    CHECK (derivation <> 'current' OR sample_size > 0)
);
CREATE INDEX review_batches_event ON review_batches(event, id DESC);
CREATE UNIQUE INDEX review_batches_current ON review_batches(event, basis_sha256)
    WHERE derivation = 'current';
CREATE TABLE review_tickets (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job bigint NOT NULL UNIQUE REFERENCES jobs(id),
    batch bigint NOT NULL REFERENCES review_batches(id),
    placard text NOT NULL REFERENCES physical_placards(code),
    event text NOT NULL REFERENCES banquet_events(code),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX review_tickets_batch ON review_tickets(batch, id);
