import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles

from app.core.ufs import UFS_BRASIL
from app.services.licitacao_service import consultar_licitacoes
from app.core.rate_limit import ApiRateLimitMiddleware


logger = logging.getLogger(__name__)
app = FastAPI(title="NEXUS")
app.add_middleware(ApiRateLimitMiddleware)

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "script-src 'self'; "
    "style-src-elem 'self' https://fonts.googleapis.com; "
    "style-src-attr 'unsafe-inline'; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self'; "
    "connect-src 'self'"
)


@app.get("/health/live", include_in_schema=False)
def health_live() -> dict[str, str]:
    """Confirma que o processo HTTP está respondendo.

    Returns:
        Estado de vida do processo.
    """
    return {"status": "ok"}


@app.get("/health/ready", include_in_schema=False)
def health_ready(response: Response) -> dict[str, str]:
    """Confirma que a aplicação pode atender consultas persistidas.

    Args:
        response: Resposta HTTP cujo status reflete a disponibilidade do banco.

    Returns:
        Estado de prontidão do serviço.
    """
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from app.database.connection import obter_engine

    try:
        with obter_engine().connect() as conexao:
            conexao.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Health check de prontidão falhou no banco de dados.")
        response.status_code = 503
        return {"status": "indisponivel"}
    return {"status": "ok"}


@app.middleware("http")
async def aplicar_headers_seguranca(request, call_next):
    resposta = await call_next(request)
    if request.url.path not in {"/docs", "/redoc", "/docs/oauth2-redirect"}:
        resposta.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    resposta.headers["X-Content-Type-Options"] = "nosniff"
    resposta.headers["X-Frame-Options"] = "DENY"
    resposta.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resposta.headers["Permissions-Policy"] = (
        "camera=(), microphone=(), geolocation=()"
    )
    return resposta


@app.get("/api/licitacoes")
def listar_licitacoes(
    uf: str | None = None,
    produto: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=25, ge=1, le=100),
    prazo_dias: int | None = Query(default=None, ge=1, le=30),
):
    uf = uf.strip().upper() if uf else None
    produto = produto.strip().lower()

    if uf is not None and uf not in UFS_BRASIL:
        raise HTTPException(
            status_code=400,
            detail="Informe uma sigla de UF válida.",
        )

    try:
        (
            total_consultado,
            total,
            resultados,
            ultima_sincronizacao,
            ultima_execucao,
        ) = consultar_licitacoes(
            estado=uf,
            produto=produto,
            page=page,
            page_size=page_size,
            prazo_dias=prazo_dias,
        )

    except Exception as erro:
        # A mensagem da exceção pode conter DSNs ou outros dados operacionais.
        logger.error("Falha na consulta persistida (tipo=%s).", type(erro).__name__)

        raise HTTPException(
            status_code=500,
            detail="Erro interno ao processar a consulta.",
        ) from erro

    return {
        "uf": uf,
        "produto": produto,
        "total_consultado": total_consultado,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
        "resultados": resultados,
        "ultima_sincronizacao": ultima_sincronizacao,
        "ultima_execucao": ultima_execucao,
    }


app.mount(
    "/",
    StaticFiles(
        directory=Path(__file__).resolve().parent.parent / "frontend",
        html=True,
    ),
    name="frontend",
)
