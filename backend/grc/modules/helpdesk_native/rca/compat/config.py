import os


def config(name: str, default=None, cast=None):
    """Avacom's settings reader (python-decouple's ``config``): the environment, else the default."""
    value = os.environ.get(name, default)
    return cast(value) if cast and value is not None else value
