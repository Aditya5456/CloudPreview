import pytest

from preview.settings import App, Policy, admission, load


def sample(**values):
    return App.model_validate({"name": "sample", "services": {"web": {"port": 8000}}, **values})


def test_shapes_and_limits():
    assert load("examples/hello/preview.yaml").shape == "Web"
    assert sample(postgres=True).shape == "Web + PostgreSQL"
    with pytest.raises(ValueError):
        sample(postgres=True, data="preserve")
    with pytest.raises(ValueError):
        sample(services={"web": {"port": 8080, "context": "../../xx"}})
    with pytest.raises(ValueError):
        sample(services={"web": {"port": 8080, "privileged": True}})
    with pytest.raises(ValueError):
        sample(services={"web": {"port": 8080, "env": {"TOKEN": "x"}}})
    with pytest.raises(ValueError):
        admission(Policy(cpu=300), sample(), [], "p1")


def test_capacity():
    assert not admission(Policy(max_previews=1), sample(), [{"key": "a", "uid": "one"}], "b")
    assert admission(Policy(max_previews=1), sample(), [{"key": "a", "uid": "one"}], "a")
