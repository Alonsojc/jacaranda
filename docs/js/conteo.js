// Conteo físico de productos. Las capturas viven únicamente en la sesión actual.
var _filasConteo = [];
var _operacionConteo = null;
var _conteoVigente = false;

function elementoConteo(id) { return document.getElementById('conteo-' + id); }
function editableConteo() { return (window._permisos || {}).inv === 'editar'; }

function hayConteoAbierto() {
  return _filasConteo.some(function(fila) { return !!fila.texto; });
}

function estadoConteo(texto, error) {
  var estado = elementoConteo('estado');
  estado.textContent = texto || '';
  estado.className = error ? 'conteo-error' : '';
}

function reiniciarConteo() {
  _filasConteo = [];
  _operacionConteo = null;
  _conteoVigente = false;
  elementoConteo('list').textContent = '';
  elementoConteo('buscar').value = '';
  elementoConteo('filtro').checked = false;
  elementoConteo('vacio').hidden = true;
  elementoConteo('resumen').textContent = '';
  elementoConteo('guardar').disabled = true;
  elementoConteo('actualizar').disabled = false;
  estadoConteo('');
}

function prepararFilaConteo(producto, anterior) {
  var esperado = Number(producto.stock_actual);
  var valido = producto.stock_actual != null && String(producto.stock_actual).trim() !== '' &&
    Number.isInteger(esperado) && Math.abs(esperado) < 100000000;
  var texto = valido && anterior ? anterior.texto : '';
  return {
    id:producto.id, nombre:producto.nombre, esperado:esperado, valido:valido, texto:texto,
    revisar:!!texto && (anterior.revisar || anterior.esperado !== esperado)
  };
}

function errorFilaConteo(fila) {
  if (!fila.valido) return 'Revisa esta existencia en Inventario.';
  if (fila.revisar) return 'La existencia cambió. Vuelve a contar y escribe el dato de nuevo o borra la captura.';
  if (fila.texto && (!/^\d+$/.test(fila.texto) || Number(fila.texto) >= 100000000)) {
    return 'Usa piezas enteras de 0 a 99,999,999.';
  }
  return '';
}

function detalleFilaConteo(fila) {
  var error = errorFilaConteo(fila);
  if (error || !fila.texto) return error;
  var diferencia = Number(fila.texto) - fila.esperado;
  return diferencia === 0 ? 'Coincide' : 'Diferencia ' + (diferencia > 0 ? '+' : '') + diferencia;
}

function renderConteo() {
  var editar = editableConteo();
  elementoConteo('instrucciones').textContent = editar
    ? 'Escribe las piezas que contaste. El 0 indica que no queda ninguna. Los campos en blanco no cambian el inventario.'
    : 'Puedes consultar las existencias. Para registrar un conteo necesitas permiso de edición.';
  elementoConteo('guardar').hidden = !editar;
  elementoConteo('pie').hidden = !editar;
  elementoConteo('list').innerHTML = _filasConteo.map(function(fila, i) {
    var nombre = escHtml(fila.nombre);
    var problema = errorFilaConteo(fila);
    var stock = fila.valido ? String(fila.esperado) + ' pzas' : 'Revisar existencia';
    return '<div class="conteo-fila" id="conteo-fila-' + i + '">' +
      '<label for="conteo-real-' + i + '"><strong>' + nombre + '</strong><small>Sistema · ' + stock + '</small>' +
      '<small id="conteo-dif-' + i + '" class="' + (problema ? 'conteo-error' : fila.texto && Number(fila.texto) !== fila.esperado ? 'conteo-dif' : '') + '">' + detalleFilaConteo(fila) + '</small></label>' +
      '<input class="conteo-input" type="text" inputmode="numeric" autocomplete="off" placeholder="Piezas" ' +
      'id="conteo-real-' + i + '" data-pid="' + fila.id + '" value="' + escHtml(fila.texto) + '" ' +
      'aria-label="Piezas contadas de ' + nombre + '" aria-describedby="conteo-dif-' + i + '" ' +
      'aria-invalid="' + !!problema + '" oninput="calcDifConteo(' + i + ',this)"' +
      (editar && fila.valido ? '' : ' disabled') + '></div>';
  }).join('');
  filtrarConteo();
}

function filtrarConteo() {
  var texto = elementoConteo('buscar').value.toLowerCase().trim();
  var soloCapturados = elementoConteo('filtro').checked;
  var visibles = 0;
  _filasConteo.forEach(function(fila, i) {
    var ocultar = (soloCapturados && !fila.texto) || !fila.nombre.toLowerCase().includes(texto);
    elementoConteo('fila-' + i).hidden = ocultar;
    if (!ocultar) visibles++;
  });
  elementoConteo('vacio').hidden = !!visibles || !_filasConteo.length;
}

function actualizarResumenConteo() {
  var total = _filasConteo.filter(function(f) { return !!f.texto; }).length;
  elementoConteo('resumen').textContent = total + ' de ' + _filasConteo.length + ' capturados';
  elementoConteo('guardar').disabled = !!_operacionConteo || !_conteoVigente || !total || !editableConteo();
}

function calcDifConteo(i, input) {
  var fila = _filasConteo[i];
  if (!fila || _operacionConteo || !editableConteo()) return;
  fila.texto = input.value.trim();
  fila.revisar = false;
  var detalle = elementoConteo('dif-' + i);
  var problema = errorFilaConteo(fila);
  detalle.textContent = detalleFilaConteo(fila);
  detalle.className = problema ? 'conteo-error' : fila.texto && Number(fila.texto) !== fila.esperado ? 'conteo-dif' : '';
  input.setAttribute('aria-invalid', String(!!problema));
  actualizarResumenConteo();
}

function bloquearConteo(operacion) {
  _operacionConteo = operacion;
  elementoConteo('actualizar').disabled = !!operacion;
  _filasConteo.forEach(function(f, i) {
    elementoConteo('real-' + i).disabled = !!operacion || !editableConteo() || !f.valido;
  });
  actualizarResumenConteo();
}

async function cargarConteo(aviso) {
  if (_operacionConteo) return;
  var version = _versionSesion;
  var carga = {};
  bloquearConteo(carga);
  estadoConteo('Actualizando existencias…');
  _conteoVigente = false;
  try {
    var datos = await apiLecturaRecuperable('/inventario/existencias');
    if (version !== _versionSesion || _operacionConteo !== carga) return;
    var previas = new Map(_filasConteo.filter(function(f) { return !!f.texto; }).map(function(f) { return [f.id,f]; }));
    _filasConteo = datos.productos.map(function(p) {
      var fila = prepararFilaConteo(p, previas.get(p.id));
      if (fila.valido) previas.delete(p.id);
      return fila;
    });
    var avisos = [];
    if (aviso) avisos.push(aviso);
    if (previas.size) {
      avisos.push('Se excluyeron por baja o por una existencia inválida: ' +
        Array.from(previas.values()).map(function(f) { return f.nombre + ' (' + f.texto + ')'; }).join(', ') + '.');
    }
    var revisar = _filasConteo.findIndex(function(f) { return f.revisar; });
    if (revisar >= 0) {
      avisos.push('Revisa las cantidades marcadas antes de guardar.');
      elementoConteo('buscar').value = '';
    }
    renderConteo();
    if (revisar >= 0) elementoConteo('fila-' + revisar).scrollIntoView({block:'nearest'});
    estadoConteo(avisos.join(' ') || (_filasConteo.length ? '' : 'No hay productos activos.'), !!avisos.length);
    _conteoVigente = true;
  } catch (e) {
    if (version !== _versionSesion || _operacionConteo !== carga) return;
    estadoConteo((aviso ? aviso + ' ' : '') + 'No se pudieron consultar las existencias. Pulsa Actualizar antes de guardar.', true);
  } finally {
    if (_operacionConteo === carga) bloquearConteo(null);
  }
}

async function guardarConteo() {
  if (_operacionConteo || !_conteoVigente || !editableConteo()) return;
  var conteos = [], diferencias = [];
  for (var i = 0; i < _filasConteo.length; i++) {
    var fila = _filasConteo[i];
    if (!fila.texto) continue;
    var error = errorFilaConteo(fila);
    if (error) {
      elementoConteo('buscar').value = '';
      filtrarConteo();
      elementoConteo('real-' + i).focus();
      estadoConteo(fila.nombre + ' · ' + error, true);
      return;
    }
    var real = Number(fila.texto);
    conteos.push({producto_id:fila.id, cantidad_contada:real, cantidad_esperada:fila.esperado});
    if (real !== fila.esperado) diferencias.push(fila.nombre + ' · ' + fila.esperado + ' → ' + real);
  }
  if (!conteos.length) return;
  var version = _versionSesion, guardado = {};
  bloquearConteo(guardado);
  try {
    if (diferencias.length) {
      var ok = await confirmarAccion({
        title:'Ajustar inventario',
        message:'Se registrarán ' + conteos.length + ' de ' + _filasConteo.length + ' productos. Revisa los cambios de existencias.',
        detail:diferencias.join('\n'), acceptText:'Guardar conteo', cancelText:'Revisar'
      });
      if (!ok || version !== _versionSesion || _operacionConteo !== guardado || !editableConteo()) return;
    }
    estadoConteo('Guardando conteo…');
    var resultado = await api('POST', '/inventario/conteo-nocturno', conteos);
    if (version !== _versionSesion || _operacionConteo !== guardado) return;
    // El POST ya se confirmó. Un fallo al refrescar no debe enviar el mismo conteo otra vez.
    reiniciarConteo();
    toast(resultado.mensaje);
    cargarProductos();
    cargarPOSProductos();
    return cargarConteo();
  } catch (e) {
    if (version !== _versionSesion || _operacionConteo !== guardado) return;
    if (e.status === 409 || e.status === 400) {
      bloquearConteo(null);
      return cargarConteo(e.message || 'El inventario cambió. Revisa tu conteo.');
    }
    if (!e.status || e.status >= 500 || e.status === 408) {
      _conteoVigente = false;
      estadoConteo('No se confirmó el guardado. Revisa los movimientos y actualiza las existencias antes de repetirlo.', true);
    } else estadoConteo(e.message || 'No se pudo guardar el conteo.', true);
  } finally {
    if (_operacionConteo === guardado) bloquearConteo(null);
  }
}
