"""Read-only metadata and gRPC capability probe; no document or model calls."""
from pathlib import Path
import json
import grpc
import pymupdf
from backend.app.services.weknora_grpc import load_protocol

root = Path('D:/Desktop/【正点原子】DNESP32S3开发板')
for path in root.glob('*.pdf'):
    with pymupdf.open(path) as doc:
        print(json.dumps({'file': str(path), 'pages': len(doc), 'bytes': path.stat().st_size}, ensure_ascii=False))
proto = load_protocol(Path('D:/Desktop/DemoProject/WeKnora/docreader/proto'))
with grpc.insecure_channel('127.0.0.1:50051') as channel:
    for method, request, response in [
        ('GetInfo', proto.GetInfoRequest(), proto.GetInfoResponse),
        ('ListEngines', proto.ListEnginesRequest(), proto.ListEnginesResponse),
    ]:
        call = channel.unary_unary('/docreader.DocReader/' + method,
            request_serializer=lambda message: message.SerializeToString(),
            response_deserializer=response.FromString)
        result = call(request, timeout=15)
        print(method, result)
