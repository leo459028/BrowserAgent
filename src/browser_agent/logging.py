import logging
import re
import sys
from pythonjsonlogger import jsonlogger

_TICKET_PARAM = re.compile(r"(ticket=)[^&\s\"']+")


class TicketRedactionFilter(logging.Filter):
    """Masks ``ticket=`` query values (live-stream credentials) in log records.

    uvicorn logs each WebSocket handshake with its full path and query string. The record keeps
    its args tuple (uvicorn's access formatter unpacks a fixed tuple); only string parts change.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "ticket=" in record.msg:
            record.msg = _TICKET_PARAM.sub(r"\1[REDACTED]", record.msg)
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(
                _TICKET_PARAM.sub(r"\1[REDACTED]", arg) if isinstance(arg, str) and "ticket=" in arg else arg
                for arg in record.args
            )
        return True


def install_ticket_redaction() -> None:
    for name in ("uvicorn.error", "uvicorn.access"):
        target = logging.getLogger(name)
        if not any(isinstance(f, TicketRedactionFilter) for f in target.filters):
            target.addFilter(TicketRedactionFilter())


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    formatter = jsonlogger.JsonFormatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s %(module)s %(funcName)s "
        "%(correlation_id)s %(trace_id)s %(span_id)s %(parent_span_id)s %(request_id)s "
        "%(task_id)s %(tenant_id)s %(actor_email)s %(event_name)s "
        "%(service_name)s %(service_version)s %(environment)s"
    )
    handler.setFormatter(formatter)
    handler.addFilter(TicketRedactionFilter())
    root.addHandler(handler)
    install_ticket_redaction()
