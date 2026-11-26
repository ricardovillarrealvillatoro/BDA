"""
Reportes descargables en PDF (fpdf2): informe de la consulta y nota SOAP.

Se generan en el servidor con los mismos datos que la página (app/reportes.py:datos_informe, app/notas.py).
Las fuentes estándar de PDF solo cubren Latin-1 (acentos y ñ incluidos); los pocos signos fuera de ese
conjunto (—, ₂, ≥, ✓ …) se sustituyen por equivalentes legibles.
"""
from datetime import datetime

from flask import Response
from fpdf import FPDF
from fpdf.fonts import FontFace

SUSTITUCIONES = {'—': '-', '–': '-', '₂': '2', '≥': '>=', '≤': '<=', '…': '...', '“': '"', '”': '"', '‘': "'",
                 '’': "'", '•': '-', '✓': 'Sí', '✗': 'No', '→': '->', '×': 'x', ' ': ' '}
TINTA = (15, 23, 42)
SECUNDARIA = (71, 85, 105)
ACENTO = (13, 148, 136)
REJILLA = (226, 232, 240)
ESTADO = {'critico': 'CRÍTICO', 'fuera_rango': 'fuera de rango', 'normal': 'normal', 'sin_rango': 'sin rango'}
DECISION = {'aceptada': 'Aceptada', 'modificada': 'Modificada', 'rechazada': 'Rechazada'}
TIPO_CONSULTA = {'consulta': 'Consulta', 'urgencia': 'Urgencia', 'hospitalizacion': 'Hospitalización'}


def texto(valor):
    t = '' if valor is None else str(valor)
    for a, b in SUSTITUCIONES.items():
        t = t.replace(a, b)
    return t.encode('latin-1', 'replace').decode('latin-1')


def num(v):
    return f"{float(v):,.2f}".rstrip('0').rstrip('.') if v is not None else '-'


class Documento(FPDF):
    def __init__(self, titulo):
        super().__init__(format='Letter')
        self.titulo = titulo
        self.emitido = datetime.now()
        self.set_margins(18, 16, 18)
        self.set_auto_page_break(True, margin=18)
        self.set_title(texto(titulo))
        self.set_author('MedAssist')
        self.alias_nb_pages()
        self.add_page()

    def header(self):
        self.set_font('Helvetica', 'B', 9)
        self.set_text_color(*ACENTO)
        self.cell(0, 5, texto('MedAssist · Copiloto clínico'), new_x='LMARGIN', new_y='NEXT')
        self.set_font('Helvetica', 'B', 14)
        self.set_text_color(*TINTA)
        self.cell(0, 8, texto(self.titulo), new_x='LMARGIN', new_y='NEXT')
        self.set_draw_color(*REJILLA)
        self.line(self.l_margin, self.get_y() + 1, self.w - self.r_margin, self.get_y() + 1)
        self.ln(4)

    def footer(self):
        self.set_y(-13)
        self.set_font('Helvetica', '', 7.5)
        self.set_text_color(*SECUNDARIA)
        self.cell(0, 5, texto(f"Datos sintéticos del proyecto académico MedAssist · Emitido {self.emitido:%d/%m/%Y %H:%M}"
                              f" · Página {self.page_no()} de {{nb}}"), align='C')

    def seccion(self, t):
        if self.get_y() > self.h - 40:
            self.add_page()
        self.ln(2)
        self.set_font('Helvetica', 'B', 11)
        self.set_text_color(*TINTA)
        self.cell(0, 7, texto(t), new_x='LMARGIN', new_y='NEXT')
        self.set_text_color(*TINTA)

    def parrafo(self, t, tam=9.5, color=TINTA, estilo=''):
        self.set_font('Helvetica', estilo, tam)
        self.set_text_color(*color)
        self.multi_cell(0, 4.8, texto(t), align='L', new_x='LMARGIN', new_y='NEXT')

    def datos(self, pares):
        """Lista etiqueta / valor en dos columnas."""
        for etiqueta, valor in pares:
            self.set_font('Helvetica', 'B', 9)
            self.set_text_color(*SECUNDARIA)
            self.cell(34, 5, texto(etiqueta))
            self.set_font('Helvetica', '', 9.5)
            self.set_text_color(*TINTA)
            self.multi_cell(0, 5, texto(valor), align='L', new_x='LMARGIN', new_y='NEXT')
        self.ln(1)

    def tabla(self, encabezados, filas, anchos, vacio):
        if not filas:
            self.parrafo(vacio, color=SECUNDARIA)
            return
        self.set_font('Helvetica', '', 8.5)
        self.set_draw_color(*REJILLA)
        with self.table(col_widths=anchos, line_height=4.6, padding=1.4, text_align='LEFT',
                        headings_style=FontFace(emphasis='BOLD', color=SECUNDARIA, fill_color=(248, 250, 252)),
                        borders_layout='HORIZONTAL_LINES') as t:
            fila = t.row()
            for e in encabezados:
                fila.cell(texto(e))
            for valores in filas:
                fila = t.row()
                for v in valores:
                    fila.cell(texto(v))
        self.ln(2)


def _nota(doc, nota, secciones):
    estado = (f"firmada el {nota['fecha_firma']:%d/%m/%Y %H:%M}" if nota['estado'] == 'firmada'
              else f"borrador sin firmar ({nota['fecha_hora']:%d/%m/%Y %H:%M})")
    doc.parrafo(f"Versión {nota['version']} · {estado} · {nota['autor']}", tam=8.5, color=SECUNDARIA)
    for campo, letra, nombre in secciones:
        doc.set_font('Helvetica', 'B', 9.5)
        doc.set_text_color(*ACENTO)
        doc.cell(0, 6, texto(f"{letra} · {nombre}"), new_x='LMARGIN', new_y='NEXT')
        doc.parrafo(nota[campo])
        doc.ln(1)


def informe_consulta(enc, p, medico, nota, diagnosticos, ordenes, prescripciones, recomendaciones):
    from app.explicaciones import OPERADORES
    from app.notas import SECCIONES
    doc = Documento(f"Informe de consulta #{enc['id_encuentro']}")
    doc.datos([
        ('Paciente', ' '.join(filter(None, [p['nombre'], p['apellido_paterno'], p['apellido_materno']])) + f" · {p['curp']} · "
                     f"{({'M': 'Masculino', 'F': 'Femenino'}).get(p['sexo'], p['sexo'])}, {int(p['edad'])} años"),
        ('Médico', f"{enc['medico']}" + (f" · {enc['especialidad']}" if enc['especialidad'] else '')
                   + f" · Cédula {medico['cedula_profesional']}"),
        ('Tipo y estado', f"{TIPO_CONSULTA.get(enc['tipo'], enc['tipo'])} · {enc['estado']}"),
        ('Periodo', f"{enc['fecha_inicio']:%d/%m/%Y %H:%M}" + (f" - {enc['fecha_fin']:%d/%m/%Y %H:%M}" if enc['fecha_fin'] else '')),
        ('Motivo', enc['motivo']),
    ])

    doc.seccion('Nota clínica SOAP')
    if nota:
        _nota(doc, nota, SECCIONES)
    else:
        doc.parrafo('La consulta no tiene nota SOAP.', color=SECUNDARIA)

    doc.seccion('Diagnósticos')
    doc.tabla(['CIE-10', 'Descripción', 'Tipo', 'Estado'],
              [[d['codigo_cie10'], d['descripcion'], d['tipo'], d['estado']] for d in diagnosticos],
              (18, 92, 25, 25), 'Sin diagnósticos.')

    doc.seccion('Resultados de estudios')
    doc.tabla(['Prueba', 'Resultado', 'Interpretación', 'Fecha'],
              [[o['prueba'],
                f"{num(o['valor_numerico'])} {o['unidad'] or ''}" if o['valor_numerico'] is not None else (o['valor_texto'] or 'Pendiente'),
                ESTADO.get(o['estado_resultado'], '-'),
                f"{o['fecha_resultado']:%d/%m/%Y %H:%M}" if o['fecha_resultado'] else '-'] for o in ordenes],
              (62, 36, 30, 32), 'No se solicitaron estudios.')

    doc.seccion('Tratamiento')
    doc.tabla(['Medicamento', 'Dosis', 'Indicación'],
              [[f"{x['nombre_comercial']} {x['presentacion']}",
                f"{x['dosis_txt']} {x['codigo_ucum']} {x['via'].lower()} cada {x['frecuencia_horas']} h",
                x['indicacion'] or '-'] for x in prescripciones],
              (60, 50, 50), 'Sin prescripciones.')

    doc.seccion('Trazabilidad del copiloto')
    doc.parrafo('Cada recomendación indica la regla y la versión que la generó, el protocolo, la evidencia usada y '
                'la decisión del médico.', tam=8.5, color=SECUNDARIA)
    if not recomendaciones:
        doc.parrafo('El copiloto no generó recomendaciones en esta consulta.', color=SECUNDARIA)
    for r in recomendaciones:
        doc.ln(1)
        doc.parrafo(f"{r['regla']} v{r['numero_version']} · {r['regla_nombre']} · prioridad {r['prioridad_asignada']} · "
                    f"{DECISION.get(r['decision'], 'Sin decisión')}", estilo='B')
        doc.parrafo(r['texto_generado'])
        doc.parrafo(f"Protocolo {r['protocolo']} {r['version_protocolo']} · generada {r['fecha_hora']:%d/%m/%Y %H:%M}",
                    tam=8.5, color=SECUNDARIA)
        if r['evidencia']:
            doc.tabla(['Variable', 'Condición', 'Valor observado', 'Resultado'],
                      [[e['variable'], f"{OPERADORES.get(e['operador'], e['operador'])} {e['umbral'] or ''} {e['unidad_umbral'] or ''}",
                        f"{e['valor_observado'] or 'sin dato'} {e['unidad'] or ''}",
                        'cumple' if e['cumplida'] else 'no cumple'] for e in r['evidencia']],
                      (60, 40, 35, 25), '')
        if r['decision']:
            doc.parrafo(f"{r['medico_decide']} ({r['fecha_decision']:%d/%m/%Y %H:%M}): {r['justificacion']}"
                        + (f" - Acción final: {r['accion_final']}" if r['accion_final'] else ''), tam=9)
    return doc


def nota_soap(enc, nota):
    from app.notas import SECCIONES
    doc = Documento(f"Nota SOAP · consulta #{enc['id_encuentro']}")
    doc.datos([
        ('Paciente', f"{enc['paciente']} · {enc['curp']} · {int(enc['edad'])} años"),
        ('Médico tratante', enc['medico']),
        ('Consulta', f"{TIPO_CONSULTA.get(enc['tipo'], enc['tipo'])} del {enc['fecha_inicio']:%d/%m/%Y %H:%M} · {enc['estado']}"),
        ('Motivo', enc['motivo']),
    ])
    doc.seccion('Nota clínica')
    _nota(doc, nota, SECCIONES)
    if nota['transcripcion']:
        doc.seccion('Transcripción de la consulta')
        doc.parrafo(nota['transcripcion'], tam=8.5, color=SECUNDARIA)
    return doc


def respuesta(doc, nombre):
    return Response(bytes(doc.output()), mimetype='application/pdf',
                    headers={'Content-Disposition': f'attachment; filename="{nombre}"'})
