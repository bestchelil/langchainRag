import json
from urllib.parse import urlsplit

from redis import Redis
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from pymilvus import MilvusClient

from backend.app.config import get_settings


def main():
    s = get_settings()
    sql = make_url(s.database_url)
    milvus = urlsplit(s.milvus_uri)
    redis_urls = [urlsplit(s.celery_broker_url), urlsplit(s.celery_result_backend)]
    print(json.dumps(dict(sql=[sql.drivername, sql.host, sql.port, sql.database],
        milvus=[milvus.hostname, milvus.port, s.milvus_collection],
        redis=[[u.hostname, u.port, u.path] for u in redis_urls],
        embedding=[urlsplit(s.embedding_base_url).hostname, s.embedding_model,
                   s.embedding_dim, bool(s.embedding_api_key)])))
    local = {'localhost', '127.0.0.1', '::1'}
    if not all(h in local for h in [sql.host, milvus.hostname, *(u.hostname for u in redis_urls)]):
        raise SystemExit('At least one storage endpoint is not loopback')
    engine = create_engine(s.database_url)
    with engine.connect() as conn:
        print('MySQL:', conn.execute(text('SELECT VERSION()')).scalar())
        print('Tables:', inspect(conn).get_table_names())
        print('Revision:', conn.execute(text('SELECT version_num FROM alembic_version')).scalar())
    client = MilvusClient(s.milvus_uri)
    print('Collections:', client.list_collections())
    for url in [s.celery_broker_url, s.celery_result_backend]:
        with Redis.from_url(url, socket_timeout=5) as redis:
            print('Redis:', redis.ping(), redis.info('server')['redis_version'])


if __name__ == '__main__':
    main()
