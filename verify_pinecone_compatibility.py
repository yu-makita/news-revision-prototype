"""既存Pineconeレコードだけを読む互換性検証。移行・書き込み機能は持たない。"""
import argparse
import json
from pinecone_client import verify_records_api_compatibility


# 明示したNamespaceの既存レコードで読み取り互換性を検証する関数
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", required=True, help="既存レコードがある本人のNamespace")
    args = parser.parse_args()
    report = verify_records_api_compatibility(args.user_id)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
