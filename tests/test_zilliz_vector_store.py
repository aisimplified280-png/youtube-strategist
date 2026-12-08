"""Unit tests for the optional Zilliz integration; no network or credentials required."""
import unittest
from unittest.mock import patch

from core.zilliz_vector_store import (
    COLLECTION_TTL_SECONDS,
    ZillizConfigurationError,
    create_zilliz_client,
    ensure_knowledge_collection,
)


class FakeClient:
    def __init__(self, exists=False, description=None):
        self.exists = exists
        self.description = description or {"fields": []}
        self.created = []
        self.altered = []

    def has_collection(self, collection_name):
        return self.exists

    def describe_collection(self, collection_name):
        return self.description

    def create_schema(self, **kwargs):
        return FakeSchema()

    def prepare_index_params(self):
        return FakeIndexParams()

    def create_collection(self, **kwargs):
        self.created.append(kwargs)
        self.exists = True

    def alter_collection_properties(self, **kwargs):
        self.altered.append(kwargs)


class FakeSchema:
    def __init__(self):
        self.fields = []

    def add_field(self, **kwargs):
        self.fields.append(kwargs)


class FakeIndexParams:
    def __init__(self):
        self.indexes = []

    def add_index(self, **kwargs):
        self.indexes.append(kwargs)


class ZillizVectorStoreTests(unittest.TestCase):
    def test_missing_credentials_fail_closed(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ZillizConfigurationError):
                create_zilliz_client()

    def test_non_https_endpoint_rejected(self):
        with self.assertRaises(ZillizConfigurationError):
            create_zilliz_client(uri="http://example.invalid", token="not-a-real-token")

    def test_client_receives_server_side_credentials(self):
        class Client:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        client = create_zilliz_client(
            uri="https://example.zillizcloud.com",
            token="username:password",
            timeout=90,
            client_class=Client,
        )
        self.assertEqual(client.kwargs["uri"], "https://example.zillizcloud.com")
        self.assertEqual(client.kwargs["token"], "username:password")
        self.assertEqual(client.kwargs["timeout"], 30)

    def test_collection_created_once_with_expected_dimension(self):
        client = FakeClient()
        with patch("pymilvus.DataType", create=True) as data_type:
            data_type.VARCHAR = "VARCHAR"
            data_type.FLOAT_VECTOR = "FLOAT_VECTOR"
            result = ensure_knowledge_collection(client, dimension=384)
        self.assertTrue(result["created"])
        self.assertEqual(client.created[0]["collection_name"], "youtube_channel_knowledge")
        self.assertEqual(client.created[0]["properties"]["collection.ttl.seconds"], str(COLLECTION_TTL_SECONDS))

    def test_existing_collection_is_not_recreated(self):
        client = FakeClient(exists=True)
        result = ensure_knowledge_collection(client)
        self.assertFalse(result["created"])
        self.assertEqual(client.created, [])
        self.assertEqual(client.altered[0]["properties"]["collection.ttl.seconds"], str(COLLECTION_TTL_SECONDS))

    def test_dimension_mismatch_fails_without_mutation(self):
        client = FakeClient(
            exists=True,
            description={"fields": [{"name": "embedding", "params": {"dim": 768}}]},
        )
        with self.assertRaises(ValueError):
            ensure_knowledge_collection(client, dimension=384)
        self.assertEqual(client.created, [])
        self.assertEqual(client.altered, [])


if __name__ == "__main__":
    unittest.main()
