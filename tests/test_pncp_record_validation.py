import pytest
import requests
from app.pncp import client


def registro_valido():
    return {
        "numeroCompra": "12/2026",
        "objetoCompra": "Compra de material",
        "unidadeOrgao": {
            "codigoUnidade": "123456",
            "municipioNome": "Rio de Janeiro",
            "ufSigla": "RJ",
        },
        "dataEncerramentoProposta": "2026-10-30T18:00:00",
    }


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"data": []},
        {"totalPaginas": 1},
        {"totalPaginas": 1, "data": None},
        {"totalPaginas": 1, "data": {}},
    ],
)
def test_resposta_pncp_com_envelope_invalido_e_rejeitada(monkeypatch, payload):
    monkeypatch.setattr(
        client,
        "buscar_pagina",
        lambda _url, _parametros, **_kwargs: payload,
    )

    with pytest.raises(requests.exceptions.RequestException):
        client.buscar_licitacoes("RJ")


def test_registro_malformado_rejeita_lote_com_indice_sem_expor_payload(
    monkeypatch,
):
    registro_invalido = registro_valido()
    registro_invalido["objetoCompra"] = "DADO INTERNO DE TESTE"
    del registro_invalido["numeroCompra"]
    monkeypatch.setattr(
        client,
        "buscar_pagina",
        lambda _url, _parametros, **_kwargs: {
            "data": [registro_valido(), registro_invalido],
            "totalPaginas": 1,
        },
    )

    with pytest.raises(requests.exceptions.RequestException) as erro:
        client.buscar_licitacoes("RJ")

    assert "posição 2" in str(erro.value)
    assert "numeroCompra" in str(erro.value)
    assert erro.value.registros_recebidos == 2
    assert erro.value.registros_com_erro == 1
    assert "DADO INTERNO DE TESTE" not in str(erro.value)


def test_ingestao_persiste_validos_e_audita_registro_malformado(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mantém o checkpoint útil sem ocultar o registro rejeitado.

    Args:
        monkeypatch: Ferramenta pytest para isolar serviço e repository.

    Returns:
        None.
    """
    from contextlib import nullcontext

    from app.repositories import licitacao_repository
    from app.services import licitacao_service

    paginas_persistidas = []
    monkeypatch.setattr(
        licitacao_repository,
        "lock_coleta_pncp",
        lambda: nullcontext(),
    )
    monkeypatch.setattr(
        licitacao_repository,
        "obter_execucao_incompleta",
        lambda _parametros: None,
    )
    monkeypatch.setattr(licitacao_repository, "iniciar_execucao", lambda _parametros: 1)
    monkeypatch.setattr(
        licitacao_repository,
        "registros_da_coleta_recente",
        lambda _parametros, _janela: None,
    )
    def salvar_pagina(
        _execucao: int,
        pagina: int,
        registros: list[dict],
        recebidos: int,
        **kwargs: object,
    ) -> None:
        """Captura os argumentos que devem ser confirmados atomicamente.

        Args:
            _execucao: Identificador da execução simulada.
            pagina: Página processada.
            registros: Registros válidos enviados ao repository.
            recebidos: Total bruto retornado pela API.
            kwargs: Metadados de falha fornecidos pelo serviço.

        Returns:
            None.
        """
        paginas_persistidas.append(
            (pagina, registros, recebidos, kwargs.get("falhas", []))
        )

    monkeypatch.setattr(
        licitacao_repository,
        "persistir_pagina_execucao",
        salvar_pagina,
    )
    monkeypatch.setattr(
        licitacao_repository,
        "concluir_execucao_incremental",
        lambda _execucao: 1,
    )
    registro_bom = registro_valido()
    registro_bom["numeroControlePNCP"] = "12345678000199-1-000001/2026"
    registro_ruim = {"objetoCompra": "DADO INTERNO DE TESTE"}
    monkeypatch.setattr(
        client,
        "buscar_pagina",
        lambda _url, _parametros, **_kwargs: {
            "data": [registro_bom, registro_ruim],
            "totalPaginas": 1,
        },
    )

    assert licitacao_service.sincronizar_licitacoes("RJ") == 1
    assert len(paginas_persistidas) == 1
    pagina, registros, recebidos, falhas = paginas_persistidas[0]
    assert pagina == 1
    assert len(registros) == 1
    assert registros[0]["numero_controle_pncp"] == registro_bom["numeroControlePNCP"]
    assert recebidos == 2
    assert falhas == [{
        "pagina": 1,
        "posicao": 2,
        "motivo": "campo 'numeroCompra' deve ser um texto não vazio.",
    }]
    assert "DADO INTERNO DE TESTE" not in str(falhas)
