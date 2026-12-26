"""Actual V3 offline t8n logs/storage; RPC identities are synthetic wrappers."""
import hashlib
import json
from eth_abi import encode
from eth_utils import keccak
from hexbytes import HexBytes
from web3 import Web3
from tests.conftest import ROOT


def load_case(chain, name, task_id, key):
    root = ROOT
    cases = json.loads((root/'tests/fixtures/native-v3/cases.json').read_text())
    folder = root/cases['cases'][name]['folder']
    address = Web3.to_checksum_address(cases['escrow'])
    receipt = json.loads((folder/'result.json').read_text())['receipts'][0]
    tx = json.loads((folder/'txs.json').read_text())[0]
    alloc = json.loads((folder/'post-alloc.json').read_text())
    output = json.loads((root/'tests/fixtures/compiled-final-02/output.json').read_text())
    layout = output['contracts']['TaskEscrow.sol']['TaskEscrow']['storageLayout']
    def read(label, member=None):
        field = next(f for f in layout['storage'] if f['label']==label)
        slot = int.from_bytes(keccak(encode(['uint256','uint256'],[key,int(field['slot'])])), 'big')
        typ = layout['types'][layout['types'][field['type']]['value']]
        offset = 0
        if member:
            field = next(f for f in typ['members'] if f['label']==member)
            slot += int(field['slot']); offset = field['offset']; typ = layout['types'][field['type']]
        word = int(alloc[address.lower()]['storage'].get('0x'+slot.to_bytes(32,'big').hex(),'0x0'),16)
        return (word >> (8*offset)) & ((1 << (8*int(typ['numberOfBytes'])))-1)
    block = 400+cases['cases'][name]['step']
    txhash = '0x'+hashlib.sha256(('SYNTHETIC RPC WRAPPER '+name).encode()).hexdigest()
    bh = HexBytes(hashlib.sha256(('SYNTHETIC BLOCK '+name).encode()).digest())
    logs = [{**log, 'topics':[HexBytes(t) for t in log['topics']], 'data':HexBytes(log['data']),
             'transactionHash':HexBytes(txhash),'blockHash':bh,'blockNumber':block,
             'transactionIndex':0,'logIndex':i,'removed':False} for i,log in enumerate(receipt['logs'])]
    chain.receipts[txhash] = {'status':int(receipt['status'],16),'to':address,'transactionHash':HexBytes(txhash),
                             'blockNumber':block,'blockHash':bh,'logs':logs}
    chain.transactions[txhash] = {'hash':HexBytes(txhash),'to':address,'from':tx['from'],
                                  'value':int(tx['value'],16),'chainId':cases['chain_id']}
    state = [read('escrows',member) for member in ['requester','helper','amount','status','createdAt','resolvedAt','votesForHelper','votesForRequester']]
    state[:2] = [Web3.to_checksum_address('0x'+a.to_bytes(20,'big').hex()) for a in state[:2]]
    chain.states[(key,block)] = state
    chain.terms[(key,block)] = [read(label) for label in ['escrowFeeBasisPoints','releaseDeadlines','disputeDeadlines']]
    chain.outcomes[(key,block)] = read('settlementOutcomes')
    chain.blocks[block] = bh
    chain.timestamps[block] = int(json.loads((folder/'env.json').read_text())['currentTimestamp'],16)
    action = name.split('_')[-1]
    return {'task_id':task_id,'action':action,'tx_hash':txhash,**({'offer_id':task_id} if action=='lock' else {})}
