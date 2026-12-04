import json
import logging

from app.services import coleta_nacional_service


def test_coleta_nacional_registra_duracao_e_status_por_uf(monkeypatch, caplog):
    """Emite um evento JSON para cada UF, inclusive quando uma falha ocorre.

    Args:
        monkeypatch: Fixture para limitar a execução a duas UFs.
        caplog: Captura os eventos enviados ao logger operacional.

    Returns:
        None.
    """
    monkeypatch.setattr(coleta_nacional_service, "UFS_BRASIL", ("AC", "AL"))
    monkeypatch.setattr(coleta_nacional_service.time, "sleep", lambda _delay: None)

    def sincronizar(uf: str) -> int:
        """Simula sucesso na primeira UF e erro operacional na segunda.

        Args:
            uf: Sigla da UF simulada.

        Returns:
            Quantidade de registros recebidos para a UF concluída.

        Raises:
            TimeoutError: Quando a UF simulada excede o prazo da origem.
        """
        if uf == "AL":
            raise TimeoutError("origem indisponível")
        return 12

    monkeypatch.setattr(
        coleta_nacional_service,
        "sincronizar_licitacoes",
        sincronizar,
    )

    with caplog.at_level(logging.INFO, logger=coleta_nacional_service.__name__):
        resumo = coleta_nacional_service.sincronizar_todas_ufs()

    eventos = [json.loads(registro.message) for registro in caplog.records]
    conclusao = next(
        evento for evento in eventos if evento["evento"] == "coleta_uf_concluida"
    )
    falha = next(
        evento for evento in eventos if evento["evento"] == "coleta_uf_falhou"
    )

    assert conclusao["uf"] == "AC"
    assert conclusao["registros_processados"] == 12
    assert conclusao["duracao_segundos"] >= 0
    assert falha["uf"] == "AL"
    assert falha["tipo_erro"] == "TimeoutError"
    assert resumo["ufs_concluidas"] == 1
    assert resumo["ufs_com_falha"] == 1
