from app.core.config import obter_janela_reuso_coleta_segundos
from app.pncp.client import buscar_licitacoes, parametros_consulta


def consultar_licitacoes(
    estado: str | None,
    produto: str = "",
    page: int = 1,
    page_size: int = 25,
    prazo_dias: int | None = None,
) -> tuple[int, int, list[dict], str | None, dict | None]:
    """Retorna apenas dados persistidos; não inicia comunicação com o PNCP."""
    from app.repositories import licitacao_repository as repositorio

    return repositorio.consultar_licitacoes(
        estado,
        produto,
        page=page,
        page_size=page_size,
        prazo_dias=prazo_dias,
    )


def sincronizar_licitacoes(estado: str) -> int:
    """Coleta uma UF e persiste cada página com seus avisos de validação.

    Args:
        estado: Sigla da unidade federativa a sincronizar.

    Returns:
        Quantidade de licitações únicas processadas.

    Raises:
        requests.exceptions.RequestException: Se a consulta ao PNCP falhar.
        SQLAlchemyError: Se a persistência do checkpoint ou dos registros falhar.
        RuntimeError: Se outra coleta mantiver o advisory lock.
    """
    from app.repositories import licitacao_repository as repositorio

    parametros = parametros_consulta(estado)
    with repositorio.lock_coleta_pncp():
        checkpoint = repositorio.obter_execucao_incompleta(parametros)
        if checkpoint is not None:
            execucao_id = checkpoint["id"]
            pagina_inicial = checkpoint["pagina_seguinte"]
            repositorio.retomar_execucao(execucao_id)
        else:
            janela_reuso = obter_janela_reuso_coleta_segundos()
            registros_reutilizados = repositorio.registros_da_coleta_recente(
                parametros,
                janela_reuso,
            )
            if registros_reutilizados is not None:
                return registros_reutilizados

            execucao_id = repositorio.iniciar_execucao(parametros)
            pagina_inicial = 1

        falhas_pagina: list[dict[str, int | str]] = []

        def registrar_registro_invalido(falha: dict[str, int | str]) -> None:
            """Acumula rejeições até confirmar a página atual.

            Args:
                falha: Metadados sanitizados do registro inválido.

            Returns:
                None.
            """
            falhas_pagina.append(falha)

        def persistir_pagina(
            pagina: int,
            _total_paginas: int,
            registros: list[dict],
            recebidos: int,
        ) -> None:
            """Persiste página e checkpoint antes de limpar rejeições locais.

            Args:
                pagina: Número da página recebida.
                _total_paginas: Total informado pelo PNCP.
                registros: Registros válidos normalizados.
                recebidos: Quantidade bruta recebida do PNCP.

            Returns:
                None.
            """
            falhas = list(falhas_pagina)
            repositorio.persistir_pagina_execucao(
                execucao_id,
                pagina,
                registros,
                recebidos,
                **({"falhas": falhas} if falhas else {}),
            )
            falhas_pagina.clear()

        try:
            buscar_licitacoes(
                estado,
                incluir_payload=True,
                parametros_base=parametros,
                ao_processar_pagina=persistir_pagina,
                ao_registro_invalido=registrar_registro_invalido,
                pagina_inicial=pagina_inicial,
            )
            registros_processados = repositorio.concluir_execucao_incremental(
                execucao_id
            )
        except Exception as erro:
            recebidos = getattr(erro, "registros_recebidos", 0)
            erros = getattr(erro, "registros_com_erro", 1)
            try:
                repositorio.falhar_execucao(
                    execucao_id,
                    erro,
                    recebidos,
                    erros,
                )
            except Exception:
                # Preserva a falha original se o banco também estiver
                # indisponível ao tentar registrar o erro.
                pass
            raise

    return registros_processados
