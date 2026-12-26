"""Explicit loopback-only entry for an existing synthetic database in THIS copy.

The Flask development transport closes every HTTP connection. This entry uses
the installed Uvicorn WSGI adapter so a load client's sessions can reuse TCP.
It is an isolated validation entry, not a production deployment configuration.
"""
import argparse
from pathlib import Path
import secrets

ROOT=Path(__file__).resolve().parent


def synthetic_database(value):
    file=Path(value).resolve()
    if not file.is_file() or not any(file.is_relative_to(ROOT/part) for part in ['instance','.test-output']):
        raise argparse.ArgumentTypeError('Existing synthetic database inside THIS copy required')
    return file


def create_server(application,port=5000):
    import uvicorn
    return uvicorn.Server(uvicorn.Config(application,interface='wsgi',host='127.0.0.1',port=port,
        lifespan='off',log_level='error',access_log=False,timeout_keep_alive=5))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=synthetic_database,required=True)
    parser.add_argument('--port',type=int,default=5000)
    args=parser.parse_args(argv)
    if not 0<=args.port<=65535:parser.error('Invalid port')
    # Configuration/credentials from ancestor .env files must never be imported.
    from app import create_app
    application=create_app({'SQLALCHEMY_DATABASE_URI':'sqlite:///'+args.database.as_posix(),
        'SECRET_KEY':secrets.token_hex(32),'AUTO_CREATE_SCHEMA':False,'DEBUG':False,
        'ETH_RPC_URL':'','ETH_SIGNER_PRIVATE_KEY':'','KIMI_API_KEY':'','BLOCKCHAIN_ANCHOR_AUTO':False,
        'SBT_CONTRACT_ADDRESS':'','ESCROW_CONTRACT_ADDRESS':'','PASSWORD_RESET_ENABLED':False},load_env=False)
    create_server(application,args.port).run()


if __name__=='__main__':main()
