import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from app.core.rate_limit import ApiRateLimitMiddleware


MensagemASGI = dict[str, Any]


def _criar_middleware() -> ApiRateLimitMiddleware:
    """Cria um limitador com uma aplicação ASGI mínima.

    Returns:
        Middleware isolado para os testes.
    """

    async def aplicacao(
        _escopo: dict[str, Any],
        _receber: Callable[[], Awaitable[MensagemASGI]],
        enviar: Callable[[MensagemASGI], Awaitable[None]],
    ) -> None:
        """Responde HTTP 200 sem depender do restante do aplicativo.

        Args:
            _escopo: Escopo ASGI da requisição.
            _receber: Função ASGI para receber o corpo da requisição.
            enviar: Função ASGI que registra a resposta.

        Returns:
            None.
        """
        await enviar({"type": "http.response.start", "status": 200, "headers": []})
        await enviar({"type": "http.response.body", "body": b"ok"})

    return ApiRateLimitMiddleware(aplicacao)


def _enviar_requisicao(
    middleware: ApiRateLimitMiddleware,
    caminho: str,
    cliente: tuple[str, int],
    cabecalhos: list[tuple[bytes, bytes]] | None = None,
) -> list[MensagemASGI]:
    """Executa uma chamada ASGI e devolve as mensagens de resposta.

    Args:
        middleware: Instância do limitador sob teste.
        caminho: Caminho HTTP da requisição.
        cliente: Endereço e porta do peer conectado.
        cabecalhos: Cabeçalhos brutos enviados na requisição.

    Returns:
        Mensagens ASGI emitidas pelo middleware.
    """
    mensagens: list[MensagemASGI] = []

    async def executar() -> None:
        """Executa o middleware com um escopo HTTP mínimo.

        Returns:
            None.
        """

        async def receber() -> MensagemASGI:
            """Fornece uma requisição HTTP vazia ao aplicativo.

            Returns:
                Mensagem ASGI de corpo completo.
            """
            return {"type": "http.request", "body": b"", "more_body": False}

        async def enviar(mensagem: MensagemASGI) -> None:
            """Captura uma mensagem enviada pelo middleware.

            Args:
                mensagem: Mensagem ASGI da resposta.

            Returns:
                None.
            """
            mensagens.append(mensagem)

        escopo = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": caminho,
            "raw_path": caminho.encode("ascii"),
            "query_string": b"",
            "headers": cabecalhos or [],
            "client": cliente,
            "server": ("test", 80),
        }
        await middleware(escopo, receber, enviar)

    asyncio.run(executar())
    return mensagens


def _cabecalhos_resposta(mensagens: list[MensagemASGI]) -> dict[bytes, bytes]:
    """Normaliza os cabeçalhos da primeira mensagem de resposta.

    Args:
        mensagens: Mensagens emitidas pelo middleware.

    Returns:
        Mapa de nomes de cabeçalho em minúsculas para seus valores.
    """
    inicio = next(
        mensagem
        for mensagem in mensagens
        if mensagem["type"] == "http.response.start"
    )
    return {nome.lower(): valor for nome, valor in inicio["headers"]}


def test_rate_limit_aplica_burst_e_responde_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Aplica a capacidade do token bucket e inclui cabeçalhos de limite.

    Args:
        monkeypatch: Ferramenta pytest para configurar o limite por processo.

    Returns:
        None.
    """
    monkeypatch.setenv("NEXUS_API_RATE_LIMIT_PER_MINUTE", "2")
    middleware = _criar_middleware()

    primeira = _enviar_requisicao(middleware, "/api/licitacoes", ("203.0.113.8", 1))
    segunda = _enviar_requisicao(middleware, "/api/licitacoes", ("203.0.113.8", 1))
    terceira = _enviar_requisicao(middleware, "/api/licitacoes", ("203.0.113.8", 1))

    assert primeira[0]["status"] == 200
    assert segunda[0]["status"] == 200
    assert terceira[0]["status"] == 429
    assert _cabecalhos_resposta(primeira)[b"x-ratelimit-limit"] == b"2"
    assert _cabecalhos_resposta(primeira)[b"x-ratelimit-remaining"] == b"1"
    assert _cabecalhos_resposta(segunda)[b"x-ratelimit-remaining"] == b"0"
    assert int(_cabecalhos_resposta(terceira)[b"retry-after"]) >= 1


def test_rate_limit_so_consume_token_em_rotas_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deixa rotas não API fora do bucket e limita as rotas API.

    Args:
        monkeypatch: Ferramenta pytest para configurar o limite por processo.

    Returns:
        None.
    """
    monkeypatch.setenv("NEXUS_API_RATE_LIMIT_PER_MINUTE", "1")
    middleware = _criar_middleware()

    rota_publica = _enviar_requisicao(middleware, "/", ("203.0.113.9", 1))
    primeira_api = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("203.0.113.9", 1),
    )
    segunda_api = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("203.0.113.9", 1),
    )

    assert rota_publica[0]["status"] == 200
    assert b"x-ratelimit-limit" not in _cabecalhos_resposta(rota_publica)
    assert primeira_api[0]["status"] == 200
    assert segunda_api[0]["status"] == 429


def test_rate_limit_confia_em_xff_somente_de_proxy_confiavel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Usa a cadeia XFF apenas quando o peer está na rede confiável.

    Args:
        monkeypatch: Ferramenta pytest para configurar limite e proxies.

    Returns:
        None.
    """
    monkeypatch.setenv("NEXUS_API_RATE_LIMIT_PER_MINUTE", "1")
    monkeypatch.setenv("NEXUS_TRUSTED_PROXY_CIDRS", "10.0.0.0/8")
    middleware = _criar_middleware()

    xff_cliente_a = [(b"x-forwarded-for", b"198.51.100.4, 10.0.0.2")]
    xff_cliente_b = [(b"x-forwarded-for", b"198.51.100.5")]
    confiavel_a = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("10.0.0.1", 80),
        xff_cliente_a,
    )
    confiavel_a_repetido = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("10.0.0.9", 80),
        xff_cliente_a,
    )
    confiavel_b = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("10.0.0.9", 80),
        xff_cliente_b,
    )
    peer_direto = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("203.0.113.7", 80),
        [(b"x-forwarded-for", b"198.51.100.7")],
    )
    peer_direto_repetido = _enviar_requisicao(
        middleware,
        "/api/licitacoes",
        ("203.0.113.7", 80),
        [(b"x-forwarded-for", b"198.51.100.8")],
    )

    assert confiavel_a[0]["status"] == 200
    assert confiavel_a_repetido[0]["status"] == 429
    assert confiavel_b[0]["status"] == 200
    assert peer_direto[0]["status"] == 200
    assert peer_direto_repetido[0]["status"] == 429
