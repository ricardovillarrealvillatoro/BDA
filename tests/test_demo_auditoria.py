"""El script de demostración de auditoría (db/demo_auditoria.py) registra lo esperado y la bitácora es inmutable."""
from db.demo_auditoria import demostrar


def test_demostracion_de_auditoria(bd):
    r = demostrar(bd, imprimir=lambda *a: None)
    hechos = [(a['username'], str(a['ip']), a['tabla'], a['accion']) for a in r['registros']]
    assert hechos == [
        ('admin', '10.20.0.11', 'PACIENTE', 'INSERT'),
        ('admin', '10.20.0.11', 'ALERGIA', 'INSERT'),
        ('helen.rostova', '10.20.0.12', 'PACIENTE', 'UPDATE'),
        ('clara.mercer', '10.20.0.13', 'ALERGIA', 'DELETE'),
        ('admin', '10.20.0.11', 'PACIENTE', 'UPDATE'),
    ]
    cambio = r['registros'][2]
    assert cambio['valores_anteriores']['telefono'] == '8100000000' and cambio['valores_nuevos']['telefono'] == '8111111111'
    assert r['registros'][3]['valores_anteriores']['sustancia_otra'] == 'Látex'   # la fila borrada se conserva
    assert r['registros'][4]['valores_nuevos']['activo'] is False
    assert 'password_hash' not in (r['registros'][0]['valores_nuevos'] or {})

    assert str(r['acceso']['ip']) == '10.20.0.12' and r['acceso']['permitido'] is False
    assert len(r['intentos']) == 5
    for sentencia, error in r['intentos']:
        assert error and 'es de solo lectura' in error, sentencia
    assert 'bitácora de consultas' in r['intentos'][-1][1]
