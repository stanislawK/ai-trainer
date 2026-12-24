"""JSON routes for admin tokens (ADR-0036, ADR-0038): `/api/admin/knowledge/`,
`/api/admin/ops/` and `/api/admin/field/`."""

from fastapi import APIRouter

from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import TokenAuthenticator
from ai_trainer.application.field_export import FieldExport
from ai_trainer.application.knowledge_file_staging import FileStaging
from ai_trainer.application.knowledge_sources import KnowledgeSources
from ai_trainer.application.knowledge_staging import KnowledgeStaging
from ai_trainer.application.ops import OpsSummaries
from ai_trainer.web.api.field import build_field_api_router
from ai_trainer.web.api.knowledge import build_knowledge_api_router
from ai_trainer.web.api.ops import build_ops_api_router


def build_api_router(
    *,
    authenticator: TokenAuthenticator,
    knowledge: KnowledgeSources,
    staging: KnowledgeStaging,
    files: FileStaging,
    read_audit: AdminApiReadRecorder,
    ops: OpsSummaries | None = None,
    field_export: FieldExport | None = None,
) -> APIRouter:
    router = APIRouter()
    router.include_router(
        build_knowledge_api_router(
            authenticator=authenticator,
            knowledge=knowledge,
            staging=staging,
            files=files,
            read_audit=read_audit,
        )
    )
    if ops is not None:
        router.include_router(
            build_ops_api_router(
                authenticator=authenticator,
                ops=ops,
                read_audit=read_audit,
            )
        )
    if field_export is not None:
        router.include_router(
            build_field_api_router(
                authenticator=authenticator,
                export=field_export,
                read_audit=read_audit,
            )
        )
    return router
