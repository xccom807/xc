"""The validation entry must refuse an original/outside DB before app startup."""
from pathlib import Path
import argparse
import pytest
from local_server import synthetic_database,main
from tests.conftest import TEST_ROOT


@pytest.mark.parametrize('path',['D:/bise/xccom/instance/app.db','../original.sqlite','file:../../original.sqlite'])
def test_local_entry_refuses_outside_db_without_connecting(path):
    with pytest.raises(argparse.ArgumentTypeError):synthetic_database(path)


def test_local_entry_never_implicitly_selects_a_database():
    with pytest.raises(SystemExit) as result:main([])
    assert result.value.code==2


def test_local_entry_cannot_inherit_chain_credentials_or_original_db(app,monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv('ETH_RPC_URL','https://must-not-be-used.invalid')
    monkeypatch.setenv('ETH_SIGNER_PRIVATE_KEY','synthetic-private-material')
    monkeypatch.setenv('DATABASE_URL','sqlite:///D:/bise/xccom/instance/app.db')
    observed={}
    def inspect(application,port):
        observed.update(application.config)
        return SimpleNamespace(run=lambda:observed.update(ran=True))
    monkeypatch.setattr('local_server.create_server',inspect)
    database=app.config['SQLALCHEMY_DATABASE_URI'].removeprefix('sqlite:///')
    main(['--database',database,'--port','0'])
    assert observed['ran']
    assert observed['SQLALCHEMY_DATABASE_URI']==app.config['SQLALCHEMY_DATABASE_URI']
    assert not any(observed[key] for key in ['ETH_RPC_URL','ETH_SIGNER_PRIVATE_KEY','KIMI_API_KEY',
        'BLOCKCHAIN_ANCHOR_AUTO','SBT_CONTRACT_ADDRESS','ESCROW_CONTRACT_ADDRESS','DEBUG','AUTO_CREATE_SCHEMA'])
