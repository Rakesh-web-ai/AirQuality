import pytest
from django.contrib.auth.models import User
from django.urls import reverse


@pytest.mark.django_db
def test_register_and_login_flow(client):
    resp = client.post(
        reverse('register'),
        {
            'username': 'testuser1',
            'password1': 'Str0ngPass!987',
            'password2': 'Str0ngPass!987',
        },
    )
    assert resp.status_code == 302
    assert User.objects.filter(username='testuser1').exists()

    bad_login = client.post('/accounts/login/', {'username': 'testuser1', 'password': 'wrong'})
    assert bad_login.status_code == 200
    assert b'Invalid username or password' in bad_login.content

    good_login = client.post(
        '/accounts/login/',
        {'username': 'testuser1', 'password': 'Str0ngPass!987'},
    )
    assert good_login.status_code == 302
    assert client.get('/').status_code == 200


@pytest.mark.django_db
def test_legacy_classifier_predict_and_logout(client):
    User.objects.create_user(username='analyst', password='Str0ngPass!987')
    client.login(username='analyst', password='Str0ngPass!987')

    resp = client.post(
        reverse('predict'),
        {
            'city': 'Delhi',
            'co': '950',
            'no2': '65',
            'so2': '45',
            'o3': '18',
            'pm25': '120',
            'pm10': '190',
        },
    )
    assert resp.status_code == 200
    body = resp.content.decode()
    assert 'Delhi' in body
    assert ('Industrial' in body) or ('Residential' in body)

    bad_resp = client.post(reverse('predict'), {'city': 'Delhi', 'co': 'not-a-number'})
    assert bad_resp.status_code == 200
    assert b'Prediction Error' in bad_resp.content

    logout_resp = client.post(reverse('logout'))
    assert logout_resp.status_code == 302
    assert client.get(reverse('home')).status_code == 302
    assert client.get(reverse('dashboard')).status_code == 200


@pytest.mark.django_db
def test_custom_404_template_renders(client):
    resp = client.get('/nonexistent-route-xyz/')
    assert resp.status_code == 404
    assert b'Page Not Found' in resp.content
