"""Acceptance regression: real CSRF for the four financial/wallet JSON writes."""
import html,re
import pytest
from tests.test_p1_security import login

@pytest.mark.parametrize('path',['/wallet/challenge','/wallet/verify','/wallet/disconnect','/api/escrow/sync'])
def test_json_write_requires_real_csrf(app,client,path):
    login(client)
    app.config['WTF_CSRF_ENABLED']=True
    page=client.get('/dashboard').get_data(as_text=True)
    token=html.unescape(re.search(r'<meta name="csrf-token" content="([^"]+)"',page).group(1))
    for headers in [{},{'X-CSRFToken':'invalid-token'}]:
        response=client.post(path,json={},headers=headers)
        assert response.status_code==400 and b'CSRF' in response.data
    response=client.post(path,json={},headers={'X-CSRFToken':token})
    assert b'CSRF token' not in response.data

def test_wallet_origin_guard_still_applies_with_valid_csrf(app,client):
    login(client);app.config['WTF_CSRF_ENABLED']=True
    page=client.get('/dashboard').get_data(as_text=True)
    token=html.unescape(re.search(r'<meta name="csrf-token" content="([^"]+)"',page).group(1))
    response=client.post('/wallet/challenge',json={'address':'0x'+'12'*20},headers={'X-CSRFToken':token,'Origin':'https://foreign.invalid','Sec-Fetch-Site':'cross-site'})
    assert response.status_code==403 and response.get_json()['code']=='wallet_origin_mismatch'
