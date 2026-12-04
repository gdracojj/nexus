import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests

from app.core.observability import registrar_evento
from app.pncp.parser import (
    RegistroPNCPInvalidoError,
    normalizar_licitacao,
    registro_para_persistencia,
)


URL_PNCP = "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta"

INTERVALO_ENTRE_PAGINAS = 2.5
TAMANHO_PAGINA_CONSULTA = 50
MAX_TENTATIVAS = 5
MAX_ESPERA_RETRY_AFTER = 60
MAX_PAGINAS_CONSULTA = 110
MAX_PAGINAS_CONSULTA_SP = 160
PRAZO_TOTAL_CONSULTA_SEGUNDOS = 300.0
TIMEOUT_REQUISICAO_SEGUNDOS = 30.0
CODIGOS_HTTP_REPETIVEIS = frozenset({408, 429, 500, 502, 503, 504})
logger = logging.getLogger(__name__)
FalhaRegistro = dict[str, int | str]


class LimitePaginacaoPNCPError(requests.exceptions.RequestException):
    """O PNCP informou mais páginas do que esta consulta aceita processar."""


def _limite_paginas_consulta(estado: str) -> int:
    if estado.strip().upper() == "SP":
        return MAX_PAGINAS_CONSULTA_SP
    return MAX_PAGINAS_CONSULTA


def parametros_consulta(
    estado: str,
    agora: datetime | None = None,
) -> dict[str, str | int]:
    """Cria os parâmetros da janela de consulta de uma UF.

    Args:
        estado: Sigla da unidade federativa.
        agora: Instante usado como início da janela; usa o relógio local se omitido.

    Returns:
        Parâmetros aceitos pelo endpoint de contratações do PNCP.
    """
    hoje = agora or datetime.now()
    return {
        "dataInicial": hoje.strftime("%Y%m%d"),
        "dataFinal": (hoje + timedelta(days=7)).strftime("%Y%m%d"),
        "codigoModalidadeContratacao": 6,
        "tamanhoPagina": TAMANHO_PAGINA_CONSULTA,
        "uf": estado,
    }


class PrazoTotalConsultaPNPCError(requests.exceptions.RequestException):
    """O prazo total da consulta ao PNCP foi excedido."""


def _verificar_prazo(prazo_final: float) -> float:
    tempo_restante = prazo_final - time.monotonic()
    if tempo_restante <= 0:
        raise PrazoTotalConsultaPNPCError(
            "O prazo total da consulta ao PNCP foi excedido."
        )
    return tempo_restante


def _aguardar_com_prazo(espera: float, prazo_final: float) -> None:
    tempo_restante = _verificar_prazo(prazo_final)
    if espera >= tempo_restante:
        raise PrazoTotalConsultaPNPCError(
            "O prazo total da consulta ao PNCP não permite outra tentativa."
        )

    time.sleep(espera)
    _verificar_prazo(prazo_final)


def _calcular_espera_retry_after(
    valor: str | None,
    agora: datetime | None = None,
) -> float | None:
    if valor is None:
        return None

    valor = valor.strip()

    if valor.isascii() and valor.isdecimal():
        segundos = valor.lstrip("0") or "0"
        if len(segundos) > len(str(MAX_ESPERA_RETRY_AFTER)):
            return MAX_ESPERA_RETRY_AFTER + 1
        espera = int(segundos)
    else:
        try:
            data_retentativa = parsedate_to_datetime(valor)
        except (TypeError, ValueError, OverflowError):
            return None

        if data_retentativa is None or data_retentativa.tzinfo is None:
            return None

        agora = agora or datetime.now(timezone.utc)
        espera = max(0, (data_retentativa - agora).total_seconds())

    return espera



def buscar_pagina(
    url: str,
    parametros: dict,
    prazo_final: float | None = None,
) -> dict:
    if prazo_final is None:
        prazo_final = time.monotonic() + PRAZO_TOTAL_CONSULTA_SEGUNDOS

    for tentativa in range(1, MAX_TENTATIVAS + 1):
        tempo_restante = _verificar_prazo(prazo_final)

        try:
            resposta = requests.get(
                url,
                params=parametros,
                timeout=min(TIMEOUT_REQUISICAO_SEGUNDOS, tempo_restante),
            )
            _verificar_prazo(prazo_final)

        except requests.exceptions.SSLError:
            raise

        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
        ):
            if tentativa == MAX_TENTATIVAS:
                raise

            espera = 2 ** tentativa

            registrar_evento(
                logger,
                "pncp_retry",
                uf=parametros.get("uf"),
                tentativa=tentativa,
                max_tentativas=MAX_TENTATIVAS,
                espera_segundos=espera,
                tipo_erro="conexao_ou_timeout",
            )

            _aguardar_com_prazo(espera, prazo_final)
            continue

        if resposta.status_code not in CODIGOS_HTTP_REPETIVEIS:
            resposta.raise_for_status()
            return resposta.json()

        retry_after = resposta.headers.get("Retry-After")
        espera = _calcular_espera_retry_after(retry_after)

        # Fallback exponencial quando Retry-After está ausente ou inválido.
        if espera is None:
            espera = 2 ** tentativa

        # Não aceita tempos de espera acima do limite configurado.
        if espera > MAX_ESPERA_RETRY_AFTER:
            raise requests.exceptions.HTTPError(
                "Retry-After excede o limite máximo"
            )

        if resposta.status_code == 429:
            motivo = "rate limitado"
        else:
            motivo = (
                f"resposta HTTP {resposta.status_code} transitória"
            )

        registrar_evento(
            logger,
            "pncp_retry",
            uf=parametros.get("uf"),
            tentativa=tentativa,
            max_tentativas=MAX_TENTATIVAS,
            espera_segundos=espera,
            status_http=resposta.status_code,
            motivo=motivo,
        )

        if tentativa == MAX_TENTATIVAS:
            resposta.raise_for_status()

        _aguardar_com_prazo(espera, prazo_final)

    raise RuntimeError("Não foi possível consultar o PNCP.")



def buscar_licitacoes(
    estado: str,
    incluir_payload: bool = False,
    parametros_base: dict[str, str | int] | None = None,
    ao_receber_registros: Callable[[int], None] | None = None,
    ao_consultar_pagina: Callable[[int, int], None] | None = None,
    ao_processar_pagina: Callable[[int, int, list[dict], int], None] | None = None,
    ao_registro_invalido: Callable[[FalhaRegistro], None] | None = None,
    pagina_inicial: int = 1,
) -> list[dict]:
    """Busca e normaliza as páginas de oportunidades de uma UF.

    Registros inválidos interrompem consultas comuns. Na ingestão persistida,
    um callback de rejeição permite avançar válidos e checkpoint em conjunto.

    Args:
        estado: Sigla da unidade federativa.
        incluir_payload: Inclui os campos persistidos e o payload original.
        parametros_base: Parâmetros comuns a todas as páginas.
        ao_receber_registros: Callback com a quantidade recebida por página.
        ao_consultar_pagina: Callback com página e quantidade recebida.
        ao_processar_pagina: Callback que persiste cada página antes de avançar.
        ao_registro_invalido: Callback que audita registros rejeitados na ingestão.
        pagina_inicial: Primeira página consultada.

    Returns:
        Registros normalizados quando não há callback de processamento.

    Raises:
        ValueError: Se a página inicial for inválida.
        requests.exceptions.RequestException: Se a resposta ou o registro
            forem inválidos.
    """
    prazo_final = time.monotonic() + PRAZO_TOTAL_CONSULTA_SEGUNDOS
    limite_paginas = _limite_paginas_consulta(estado)

    if (
        isinstance(pagina_inicial, bool)
        or not isinstance(pagina_inicial, int)
        or pagina_inicial < 1
    ):
        raise ValueError("pagina_inicial deve ser um inteiro maior ou igual a 1.")

    if parametros_base is None:
        parametros_base = parametros_consulta(estado)

    pagina = pagina_inicial
    licitacoes_normalizadas = []
    registros_recebidos = 0

    while True:
        _verificar_prazo(prazo_final)

        parametros = {**parametros_base, "pagina": pagina}

        dados = buscar_pagina(
            URL_PNCP,
            parametros,
            prazo_final=prazo_final,
        )
        _verificar_prazo(prazo_final)

        if not isinstance(dados, dict):
            raise requests.exceptions.RequestException(
                "PNCP retornou uma resposta que não é um objeto JSON."
            )

        total_paginas = dados.get("totalPaginas")
        if (
            isinstance(total_paginas, bool)
            or not isinstance(total_paginas, int)
            or total_paginas < 0
        ):
            raise requests.exceptions.RequestException(
                "PNCP retornou um total de páginas inválido."
            )

        if total_paginas > limite_paginas:
            raise LimitePaginacaoPNCPError(
                f"PNCP informou {total_paginas} páginas; "
                f"o limite desta consulta é {limite_paginas}."
            )

        licitacoes_pagina = dados.get("data")
        if not isinstance(licitacoes_pagina, list):
            raise requests.exceptions.RequestException(
                "PNCP retornou o campo 'data' fora do formato de lista."
            )
        if total_paginas == 0 and licitacoes_pagina:
            raise requests.exceptions.RequestException(
                "PNCP retornou registros com total de páginas igual a zero."
            )

        pagina_normalizada = []
        recebidos_nesta_pagina = len(licitacoes_pagina)
        registros_recebidos += recebidos_nesta_pagina
        for indice, licitacao in enumerate(licitacoes_pagina, start=1):
            _verificar_prazo(prazo_final)
            try:
                if incluir_payload:
                    pagina_normalizada.append(registro_para_persistencia(licitacao))
                else:
                    pagina_normalizada.append(normalizar_licitacao(licitacao))
            except RegistroPNCPInvalidoError as erro:
                if (
                    incluir_payload
                    and ao_processar_pagina is not None
                    and ao_registro_invalido is not None
                ):
                    # Na ingestão persistida, rejeita só o registro ruim para
                    # que os válidos e o checkpoint da página possam avançar juntos.
                    falha = {
                        "pagina": pagina,
                        "posicao": indice,
                        "motivo": str(erro)[:200],
                    }
                    logger.warning(
                        "Registro PNCP rejeitado; página=%s posição=%s motivo=%s",
                        pagina,
                        indice,
                        falha["motivo"],
                    )
                    ao_registro_invalido(falha)
                    continue

                falha = requests.exceptions.RequestException(
                    f"PNCP retornou registro inválido na página {pagina}, "
                    f"posição {indice}: {erro}"
                )
                falha.registros_recebidos = registros_recebidos
                falha.registros_com_erro = 1
                raise falha from erro

        if ao_processar_pagina is not None:
            ao_processar_pagina(
                pagina,
                total_paginas,
                pagina_normalizada,
                recebidos_nesta_pagina,
            )
        else:
            licitacoes_normalizadas.extend(pagina_normalizada)

        if ao_receber_registros is not None:
            ao_receber_registros(recebidos_nesta_pagina)
        if ao_consultar_pagina is not None:
            ao_consultar_pagina(pagina, recebidos_nesta_pagina)

        registrar_evento(
            logger,
            "pncp_pagina_processada",
            uf=estado,
            pagina=pagina,
            total_paginas=total_paginas,
            registros_recebidos=recebidos_nesta_pagina,
            registros_validos=len(pagina_normalizada),
            registros_invalidos=recebidos_nesta_pagina - len(pagina_normalizada),
        )

        if pagina >= total_paginas:
            break

        pagina += 1

        _aguardar_com_prazo(INTERVALO_ENTRE_PAGINAS, prazo_final)
    _verificar_prazo(prazo_final)
    return licitacoes_normalizadas
