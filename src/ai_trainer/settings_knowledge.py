"""Knowledge upload, ingestion worker and PMC staging settings (ADR-0036), kept apart from
`settings.py` so both stay within the module size rule (ADR-0003). Nothing here reads the
environment."""

from pydantic import BaseModel, Field

from ai_trainer.settings_values import PublicOrigin


class KnowledgeIngestSettings(BaseModel):
    """Ingest worker lease, index rebuild memory, PMC bucket and upload size (ADR-0036)."""

    # The worker's lease, renewed every third of it; a lapsed one is taken over, so a killed
    # worker's source restarts within about a minute (#462). The idle poll interval. A source
    # taken over more than `max_takeovers` times fails as `worker_crashed`.
    knowledge_ingest_lease_seconds: float = Field(default=60.0, ge=30)
    knowledge_ingest_poll_seconds: float = Field(default=5.0, gt=0)
    knowledge_ingest_max_takeovers: int = Field(default=2, ge=0)
    # Ingestion (ADR-0036). Inputs per embedding call, about 13,000 tokens: DeepInfra lists no
    # array cap (`list-model-endpoints`, 2026-11-07, #462). Attempts per batch on 429.
    knowledge_embedding_batch_size: int = Field(default=32, ge=1, le=256)
    knowledge_embedding_max_attempts: int = Field(default=5, ge=1)
    # `rebuild-knowledge-index`'s maintenance_work_mem, at most the db's 256 MiB shm (#462).
    knowledge_index_build_memory_mb: int = Field(default=256, ge=64, le=256)
    # PMC's Cloud Service bucket, public and anonymous, read by PMC ID when an admin token stages
    # papers (ADR-0036, #458). The timeout bounds one article's two GETs together; at most 10, so
    # a request's 20 articles, five at a time, answer well inside Cloudflare's 100 seconds.
    pmc_bucket_url: PublicOrigin = "https://pmc-oa-opendata.s3.amazonaws.com"
    pmc_timeout_seconds: float = Field(default=8.0, gt=0, le=10)
    # The `ingest` worker's download of an approved article's JATS (#463): one deadline for the
    # file's GET. Longer than the staging request's, since it is off any request and a file can
    # be several megabytes; well under the worker's lease.
    pmc_jats_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    # The largest knowledge file an admin may upload, in MiB (ADR-0033). At most 90, so the form
    # fits Caddy's and Cloudflare's 100 MB on that route (ADR-0029).
    knowledge_max_upload_mb: int = Field(default=50, ge=1, le=90)
