
import pytest

from app.core.exceptions import VectorValidationError
from app.core.vector import Vector


def test_vector_creation():
    vector = Vector("v1", (1, 2, 3))

    assert vector.id == "v1"
    assert vector.dimension == 3
    assert vector.values == (1.0, 2.0, 3.0)


def test_vector_supports_arbitrary_dimensions():
    vector = Vector("v1", tuple(range(768)))

    assert vector.dimension == 768


def test_empty_id_rejected():
    with pytest.raises(VectorValidationError):
        Vector("", (1, 2))


def test_empty_vector_rejected():
    with pytest.raises(VectorValidationError):
        Vector("v1", ())


def test_nan_rejected():
    with pytest.raises(VectorValidationError):
        Vector("v1", (float("nan"),))


def test_infinity_rejected():
    with pytest.raises(VectorValidationError):
        Vector("v1", (float("inf"),))


def test_boolean_values_rejected():
    with pytest.raises(VectorValidationError):
        Vector("v1", (True, 1))


def test_metadata_is_copied():
    metadata = {"category": "AI"}
    vector = Vector("v1", (1, 2), metadata)

    metadata["category"] = "changed"

    assert vector.metadata["category"] == "AI"


def test_metadata_cannot_be_modified():
    vector = Vector("v1", (1, 2), {"category": "AI"})

    with pytest.raises(TypeError):
        vector.metadata["category"] = "changed"


def test_non_iterable_values_rejected():
    with pytest.raises(
        VectorValidationError, match="Vector values must be iterable"
    ):
        Vector("v1", 123)


def test_non_mapping_metadata_rejected():
    with pytest.raises(
        VectorValidationError, match="Metadata must be a mapping"
    ):
        Vector("v1", (1, 2), ["not", "a", "mapping"])
