import logging
import time
from typing import Any

from app.core.observability import registrar_evento
from app.services.licitacao_service import sincronizar_licitacoes


UFS_BRASIL = (
    "AC", "AL", "AP", "AM", "BA", "CE", "DF",
    "ES", "GO", "MA", "MT", "MS", "MG", "PA",
    "PB", "PR", "PE", "PI", "RJ", "RN", "RS",
    "RO", "RR", "SC", "SP", "SE", "TO",
)

INTERVALO_ENTRE_UFS = 5.0
logger = logging.getLogger(__name__)


def sincronizar_todas_ufs() -> dict[str, Any]:
    """Sincroniza as 27 UFs e registra métricas operacionais por UF.

    Uma falha individual é registrada e não interrompe as demais coletas.

    Returns:
        Resumo agregado das UFs concluídas e com falha.
    """

    inicio_nacional = time.monotonic()
    resultados: list[dict[str, Any]] = []

    for indice, uf in enumerate(UFS_BRASIL):
        inicio = time.monotonic()
        registrar_evento(logger, "coleta_uf_iniciada", uf=uf)

        try:
            quantidade = sincronizar_licitacoes(uf)
            duracao = round(time.monotonic() - inicio, 3)

            resultados.append({
                "uf": uf,
                "status": "concluida",
                "registros_processados": quantidade,
                "erro": None,
            })

            registrar_evento(
                logger,
                "coleta_uf_concluida",
                uf=uf,
                status="concluida",
                registros_processados=quantidade,
                duracao_segundos=duracao,
            )

        except Exception as erro:
            duracao = round(time.monotonic() - inicio, 3)
            resultados.append({
                "uf": uf,
                "status": "falhou",
                "registros_processados": 0,
                "erro": type(erro).__name__,
            })

            registrar_evento(
                logger,
                "coleta_uf_falhou",
                uf=uf,
                status="falhou",
                tipo_erro=type(erro).__name__,
                duracao_segundos=duracao,
            )

        # Aguarda antes de iniciar a próxima UF.
        if indice < len(UFS_BRASIL) - 1:
            time.sleep(INTERVALO_ENTRE_UFS)

    concluidas = sum(
        resultado["status"] == "concluida"
        for resultado in resultados
    )

    falhas = sum(
        resultado["status"] == "falhou"
        for resultado in resultados
    )

    total_registros = sum(
        resultado["registros_processados"]
        for resultado in resultados
    )

    resumo = {
        "total_ufs": len(UFS_BRASIL),
        "ufs_concluidas": concluidas,
        "ufs_com_falha": falhas,
        "total_registros_processados": total_registros,
        "duracao_segundos": round(time.monotonic() - inicio_nacional, 3),
        "resultados": resultados,
    }
    registrar_evento(logger, "coleta_nacional_finalizada", **resumo)
    return resumo
