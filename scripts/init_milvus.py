"""Create the independent code collection. Existing collections are never replaced.

Adapted from EduAgent/scripts/init_milvus.py: retain dense/sparse index recipes,
replace educational metadata, and remove reset/drop and automatic load behavior.
Run from the project root: python -m scripts.init_milvus
"""

from pymilvus import DataType, MilvusClient

from backend.config import get_settings

VECTOR_DIM = 1024


def build_schema(client: MilvusClient):
    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
    schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=VECTOR_DIM)
    schema.add_field("sparse_embedding", DataType.SPARSE_FLOAT_VECTOR)
    schema.add_field("content", DataType.VARCHAR, max_length=8192)
    schema.add_field("repository", DataType.VARCHAR, max_length=512)
    schema.add_field("commit", DataType.VARCHAR, max_length=64)
    schema.add_field("file_path", DataType.VARCHAR, max_length=1024)
    schema.add_field("symbol", DataType.VARCHAR, max_length=512)
    schema.add_field("start_line", DataType.INT64)
    schema.add_field("end_line", DataType.INT64)
    schema.add_field("source_name", DataType.VARCHAR, max_length=1024)
    schema.add_field("content_hash", DataType.VARCHAR, max_length=64)
    return schema


def build_index_params(client: MilvusClient):
    params = client.prepare_index_params()
    params.add_index(
        field_name="embedding", index_type="HNSW", metric_type="COSINE",
        params={"M": 16, "efConstruction": 256},
    )
    params.add_index(
        field_name="sparse_embedding", index_type="SPARSE_INVERTED_INDEX",
        metric_type="IP", params={"drop_ratio_build": 0.2},
    )
    for field in ("repository", "commit"):
        params.add_index(field_name=field, index_type="INVERTED")
    return params


def main() -> None:
    settings = get_settings()
    client = MilvusClient(uri=settings.milvus_uri, timeout=30)
    try:
        if client.has_collection(settings.milvus_collection, timeout=30):
            raise SystemExit("Target collection already exists; stopped without changes.")
        client.create_collection(
            collection_name=settings.milvus_collection, schema=build_schema(client), timeout=60,
        )
        client.create_index(
            collection_name=settings.milvus_collection,
            index_params=build_index_params(client), timeout=60,
        )
        print("Created devagent_code with dense/sparse and repository/commit indexes; not loaded.")
    finally:
        client.close()


if __name__ == "__main__":
    main()
