"""Varsayılan salon silindiğinde kalan salonlardan rastgele birini varsayılan atama testleri."""


def _create_gym(client, auth_headers, name: str, is_default: bool) -> dict:
    res = client.post(
        "/api/expert-data/gyms",
        headers=auth_headers,
        json={"name": name, "equipment": ["barbell", "dumbbell"], "is_default": is_default},
    )
    assert res.status_code == 200
    gyms = res.json()["gyms"]
    return next(g for g in gyms if g["name"] == name)


def test_deleting_default_gym_randomly_reassigns_default(client, auth_headers):
    g1 = _create_gym(client, auth_headers, "Salon Alpha", True)
    g2 = _create_gym(client, auth_headers, "Salon Beta", False)
    g3 = _create_gym(client, auth_headers, "Salon Gamma", False)

    # 1. Varsayılan olmayan salon silinirse mevcut varsayılan korunmalı
    res_del_beta = client.delete(f"/api/expert-data/gyms/{g2['id']}", headers=auth_headers)
    assert res_del_beta.status_code == 200
    gyms_after_beta = res_del_beta.json()["gyms"]
    default_after_beta = [g for g in gyms_after_beta if g["is_default"]]
    assert len(default_after_beta) == 1
    assert default_after_beta[0]["id"] == g1["id"]

    # 2. Yeniden 3. salonu ekleyip varsayılan salonu silince kalanlardan biri otomatik varsayılan olmalı
    g4 = _create_gym(client, auth_headers, "Salon Delta", False)
    res_del_default = client.delete(f"/api/expert-data/gyms/{g1['id']}", headers=auth_headers)
    assert res_del_default.status_code == 200
    gyms_after_default = res_del_default.json()["gyms"]
    assert len(gyms_after_default) == 2

    new_defaults = [g for g in gyms_after_default if g["is_default"]]
    assert len(new_defaults) == 1
    assert new_defaults[0]["id"] in {g3["id"], g4["id"]}

    # 3. Kalan tüm salonlar silindiğinde liste boş kalmalı
    for rem in list(gyms_after_default):
        res_rem = client.delete(f"/api/expert-data/gyms/{rem['id']}", headers=auth_headers)
        assert res_rem.status_code == 200
    assert res_rem.json()["gyms"] == []
