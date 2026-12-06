"""Configuration for the Question Paper Generator using pydantic-settings."""

from functools import lru_cache
from urllib.parse import quote as urlquote

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # ─── LLM Provider Selection ────────────────────────────────────────────────
    # Set to "ollama" or "openai"
    llm_provider: str = "ollama"

    # ─── Ollama Settings ───────────────────────────────────────────────────────
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3:8b"
    ollama_temperature: float = 0.7
    ollama_embedding_model: str = "nomic-embed-text"

    # ─── OpenAI / Azure OpenAI Settings ────────────────────────────────────────
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    openai_base_url: str = ""  # Optional: custom OpenAI-compatible base URL
    openai_embedding_model: str = "text-embedding-3-small"

    # Azure OpenAI
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_deployment: str = "gpt-4o"
    azure_openai_embedding_deployment: str = "text-embedding-3-small"
    azure_openai_api_version: str = "2024-08-01-preview"

    # ─── Embedding Settings ────────────────────────────────────────────────────
    # Set to "ollama" or "openai"
    embedding_provider: str = "ollama"

    # ─── Azure Document Intelligence ───────────────────────────────────────────
    azure_doc_intel_endpoint: str = ""
    azure_doc_intel_key: str = ""

    # ─── Vector Store Provider Selection ───────────────────────────────────────
    # Set to "local" (default — in-memory, no setup), "postgres", or "azure_ai_search".
    # See app/services/vector_store/ — this is the only switch needed to move
    # between backends; no code changes required.
    vector_store_provider: str = "local"

    # ─── Azure AI Search ───────────────────────────────────────────────────────
    azure_search_endpoint: str = ""
    azure_search_key: str = ""
    azure_search_index: str = "question-paper-chunks"

    # ─── PostgreSQL with pgvector ──────────────────────────────────────────────
    # Primary connection string (e.g. postgresql+asyncpg://user:password@host:5432/dbname).
    # If DATABASE_URL is set to a PostgreSQL URL, it is used directly.
    # Otherwise, individual settings below are assembled into a connection URL.
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "edusol_qpg"
    postgres_user: str = "postgres"
    postgres_password: str = ""
    postgres_ssl_mode: str = "prefer"

    # ─── Chroma DB ─────────────────────────────────────────────────────────────
    # Local embedded vector store — no separate service needed.
    chroma_collection: str = "question-paper-chunks"

    # ─── Azure Blob Storage ────────────────────────────────────────────────────
    azure_storage_connection_string: str = ""
    blob_connection_string: str = ""
    azure_blob_container: str = "source-documents"

    # ─── Database ──────────────────────────────────────────────────────────────
    # App tables (books, users, exams, ...). Leave DATABASE_URL empty to use the
    # PostgreSQL server from POSTGRES_* above (when POSTGRES_PASSWORD is set),
    # otherwise the local SQLite file. See `app_database_url`.
    database_url: str = ""
    redis_url: str = "redis://localhost:6379/0"
    # Connection pool (PostgreSQL). Students fetching papers at exam start hit the
    # DB together, so connections are reused. 0 = no pooling (NullPool).
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # ─── Langfuse ──────────────────────────────────────────────────────────────
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # ─── MLflow ────────────────────────────────────────────────────────────────
    mlflow_tracking_uri: str = "http://localhost:5000"

    # ─── Application ────────────────────────────────────────────────────────────
    environment: str = "development"
    log_level: str = "INFO"
    secret_key: str

    # ─── Authentication ────────────────────────────────────────────────────────
    access_token_expire_minutes: int = 60 * 24  # 24 hours
    password_hash_iterations: int = 600_000  # PBKDF2-SHA256 (OWASP recommendation)
    # Comma-separated browser origins allowed to call the API, e.g.
    # "https://exams.example.com,http://localhost:8443". "*" allows any origin.
    cors_allowed_origins: str = "*"

    # First admin account, created at startup if the username doesn't exist.
    # Leave empty to skip. tenant_id must be a UUID (same as books.tenant_id).
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: str = ""
    bootstrap_admin_tenant_id: str = ""
    bootstrap_admin_full_name: str = "Administrator"

    # ─── MCQ Exams ─────────────────────────────────────────────────────────────
    # False: exam endpoints only check the token is valid (signature + expiry);
    #        tenant and user details are taken from the request.
    # True:  token must carry sub/role/tenant_id from /auth/login, the role must
    #        fit the endpoint, and request user details must match the token.
    exam_require_user_claims: bool = False
    mcq_max_questions: int = 200     # per exam
    mcq_batch_size: int = 5          # MCQs requested per LLM call
    mcq_llm_concurrency: int = 4     # LLM calls in flight per process
    mcq_max_retries: int = 4         # extra LLM calls per chapter/difficulty to fill shortfalls
    mcq_context_chunks: int = 10     # chunks retrieved per chapter as source context


    @property
    def uses_postgres_app_db(self) -> bool:
        if self.database_url:
            return self.database_url.startswith(("postgresql", "postgres"))
        return bool(self.postgres_password)

    def postgres_sqlalchemy_url(self, driver: str = "asyncpg") -> str:
        """SQLAlchemy URL for the POSTGRES_* server with the given driver (asyncpg or psycopg)."""
        auth = self.postgres_user
        if self.postgres_password:
            auth += f":{urlquote(self.postgres_password, safe='')}"
        url = f"postgresql+{driver}://{auth}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        if self.postgres_ssl_mode:
            # asyncpg takes `ssl`, psycopg takes `sslmode`
            url += f"?{'ssl' if driver == 'asyncpg' else 'sslmode'}={self.postgres_ssl_mode}"
        return url

    @property
    def app_database_url(self) -> str:
        """Async SQLAlchemy URL for the app tables."""
        if self.database_url:
            if self.database_url.startswith(("postgresql://", "postgres://")):
                return "postgresql+asyncpg://" + self.database_url.split("://", 1)[1]
            return self.database_url
        if self.postgres_password:
            return self.postgres_sqlalchemy_url("asyncpg")
        return "sqlite+aiosqlite:///question_paper.db"


@lru_cache()
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()


settings = get_settings()