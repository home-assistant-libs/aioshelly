"""JSON helper."""

from typing import Any

import meteorjson

JSONDecodeError = meteorjson.JSONDecodeError
json_loads = meteorjson.loads


def json_encoder_default(obj: Any) -> Any:
    """Convert objects."""
    if isinstance(obj, set | tuple):
        return list(obj)
    raise TypeError


def json_dumps(data: Any) -> str:
    """Dump json string."""
    return meteorjson.dumps(
        data,
        option=meteorjson.OPT_NON_STR_KEYS,
        default=json_encoder_default,
    ).decode("utf-8")


def json_bytes(data: Any) -> bytes:
    """Dump json bytes."""
    return meteorjson.dumps(
        data,
        option=meteorjson.OPT_NON_STR_KEYS,
        default=json_encoder_default,
    )
