import argparse
from datetime import timedelta

from app.core.auth import create_access_token


def main() -> None:
    parser = argparse.ArgumentParser(description="生成用于本地开发的 JWT")
    parser.add_argument("--user-id", required=True, help="用户唯一标识")
    parser.add_argument(
        "--expires-in",
        type=int,
        default=86400,
        help="有效期秒数，默认 86400",
    )
    args = parser.parse_args()
    print(create_access_token(args.user_id, timedelta(seconds=args.expires_in)))


if __name__ == "__main__":
    main()
