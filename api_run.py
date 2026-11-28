import argparse

from lesson.contract import fields
from lesson.service import GET_ROUTES, main as serve


def health(connection, query):
    fields(query, ())
    return {"status": "ready"}


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--host", choices=("127.0.0.1",), required=True)
    _, service_args = parser.parse_known_args()
    GET_ROUTES["/health"] = health
    serve(service_args)


if __name__ == "__main__":
    main()
