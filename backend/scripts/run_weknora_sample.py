"""One explicitly selected local PDF parse; no model, SQL or vector operations."""
from pathlib import Path
from backend.app.services.weknora_grpc import load_protocol, parse_file
from backend.app.services.parse_artifacts import save_parse_artifact


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--engine', choices=['builtin', 'opendataloader'], default='builtin')
    args = parser.parse_args()
    source = Path('D:/Desktop/【正点原子】DNESP32S3开发板/DNESP32S3 V1.0 硬件参考手册.pdf')
    protocol = load_protocol(Path('D:/Desktop/DemoProject/WeKnora/docreader/proto'))
    parsed = parse_file('127.0.0.1:50051', source, protocol=protocol, timeout=600,
                        engine=args.engine)
    run = save_parse_artifact(Path('D:/Desktop/WeKnora解析验收'), parsed, engine=args.engine)
    print('OUTPUT:', str(run))
    print('MARKDOWN_CHARS:', len(parsed.markdown))
    print('IMAGES:', len(parsed.images))
    print('SOURCE_SPANS:', len(parsed.sources))


if __name__ == '__main__':
    main()
