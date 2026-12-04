import json
import logging
from typing import Any


def registrar_evento(
    logger: logging.Logger,
    evento: str,
    **campos: Any,
) -> None:
    """Emite um evento JSON para agregação por sistemas de logs.

    Args:
        logger: Logger que receberá a linha estruturada.
        evento: Nome estável do evento operacional.
        **campos: Metadados escalares associados ao evento.

    Returns:
        None.
    """
    mensagem = json.dumps(
        {"evento": evento, **campos},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    logger.info(mensagem)
