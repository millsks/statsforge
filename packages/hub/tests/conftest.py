import pytest

try:
    import sqlalchemy
except ImportError:  # where the hub doesn't run
    sqlalchemy = None


@pytest.fixture(autouse=True)
def close_databases():
    """Python complains about a connection that a test left open, and then whichever test runs at that moment fails."""
    if sqlalchemy is None:
        yield
        return
    used = set()

    def remember(connection):
        used.add(connection.engine)

    sqlalchemy.event.listen(sqlalchemy.Engine, "engine_connect", remember)
    yield
    sqlalchemy.event.remove(sqlalchemy.Engine, "engine_connect", remember)
    for engine in used:
        engine.dispose()
