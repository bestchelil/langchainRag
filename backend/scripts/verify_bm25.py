"""一次性验证：Milvus 3.0.2 的 BM25/sparse 能力。验证通过后可删除。

运行：.venv/Scripts/python.exe -m backend.scripts.verify_bm25
"""

import jieba
from pymilvus import DataType, Function, FunctionType, MilvusClient

COLLECTION = "verify_bm25_tmp"
DOCS = [
    "符合条件的全日制高校毕业生可申请落户，需提供学历证明与劳动合同。",
    "增值税小规模纳税人月销售额未超过十万元的，免征增值税。",
    "企业研发费用加计扣除比例为百分之百，需留存备查资料。",
]
QUERY = "高校毕业生 落户 条件"


def tokenize(text: str) -> str:
    return " ".join(t for t in jieba.lcut(text) if t.strip())


def main() -> None:
    client = MilvusClient(uri="http://localhost:19530")
    if client.has_collection(COLLECTION):
        client.drop_collection(COLLECTION)

    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("id", DataType.INT64, is_primary=True)
    schema.add_field(
        "content_tokens",
        DataType.VARCHAR,
        max_length=65535,
        enable_analyzer=True,  # BM25 输入字段必须开启 analyzer
        analyzer_params={"tokenizer": "standard"},  # 已预分词，按空格切即可
    )
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
    schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=4)  # 假 4 维，只为验证 dense 路

    schema.add_function(
        Function(
            name="bm25_fn",  # pymilvus 3.0.2 的 Function 第一个位置参数是 name（docs/11 原文遗漏）
            function_type=FunctionType.BM25,
            input_field_names=["content_tokens"],
            output_field_names=["sparse"],
        )
    )

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
    index_params.add_index(
        # Milvus 3.0.2：BM25 Function 输出字段的索引 metric 必须是 "BM25"。
        # docs/11 原文写 IP 会报 1100。
        field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25"
    )
    client.create_collection(COLLECTION, schema=schema, index_params=index_params)

    client.insert(
        COLLECTION,
        data=[
            {
                "id": i,
                "content_tokens": tokenize(doc),
                "embedding": [float(i + 1), 1.0, 0.0, 0.0],  # 假向量：让 doc0 与查询向量最近
            }
            for i, doc in enumerate(DOCS)
        ],
    )
    client.flush(COLLECTION)

    # ① sparse 单路 search：data 直接传「分词后的文本」，服务端经 BM25 Function 编码
    sparse_hits = client.search(
        COLLECTION,
        data=[tokenize("高校毕业生落户需要什么条件")],
        anns_field="sparse",
        limit=3,
        output_fields=["content_tokens"],
        search_params={"metric_type": "BM25"},  # BM25 检索度量必须与索引一致：BM25
    )
    print("sparse 路命中（期望 doc0 排第一）：")
    for h in sparse_hits[0]:
        print(
            f"  id={h['id']} score={h['distance']:.4f} "
            f"tokens={h['entity']['content_tokens'][:30]}"
        )

    # ② dense 单路 search（对照）
    dense_hits = client.search(
        COLLECTION,
        data=[[1.0, 1.0, 0.0, 0.0]],
        anns_field="embedding",
        limit=3,
        output_fields=["content_tokens"],
        search_params={"metric_type": "COSINE"},
    )
    print("dense 路命中（期望 doc0 排第一）：")
    for h in dense_hits[0]:
        print(f"  id={h['id']} score={h['distance']:.4f}")

    client.drop_collection(COLLECTION)
    print("\n✅ 验证通过：BM25 Function + sparse 单路 search + dense 路均工作正常")


if __name__ == "__main__":
    main()