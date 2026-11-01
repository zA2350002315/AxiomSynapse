from unittest.mock import patch
from urllib.error import HTTPError, URLError
import pytest
from app.config.models import discover_models


@pytest.mark.parametrize("base,code,expected", [
    ("https://ark.cn-beijing.volces.com/api/plan/v3",404,"请手动填写"),
    ("https://example.com/v1",404,"HTTP 404"),
    ("https://example.com/v1",401,"API Key"),
    ("https://example.com/v1",403,"权限"),
])
def test_discovery_http_errors_are_actionable(base, code, expected):
    with patch("urllib.request.urlopen",side_effect=HTTPError(base,code,"private upstream body",{},None)):
        with pytest.raises(ValueError,match=expected) as error:
            discover_models(base,"secret-key",strict=True)
        assert "secret-key" not in str(error.value)
        assert discover_models(base,"secret-key") == []


def test_discovery_network_failure_is_not_empty_success():
    with patch("urllib.request.urlopen",side_effect=URLError("private proxy details")):
        with pytest.raises(ValueError,match="网络"):
            discover_models("https://example.com/v1",strict=True)
