/* global api, esAdminActual, _currentUser, _posCanal, _versionSesion, TOKEN, cerrarModal, moduloDesactivado,
          cargarPOSProductos, cargarCafeteriaProductos */
(function () {
  'use strict';
  const byId = id => document.getElementById(id);
  const panel = byId('ue-panel'), body = byId('ue-body'), tabs = byId('ue-tabs');
  const banner = byId('ue-alerta'), notice = byId('ue-noticia');
  const root = '/uber-eats/operacion';
  const offline = () => navigator.onLine === false || document.hidden;
  const amount = cents => cents == null ? 'Sin precio' : '$' + (cents / 100).toFixed(2);
  const date = sec => new Date(sec * 1000).toLocaleString('es-MX', {
    timeZone:'America/Mexico_City', day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'
  });
  const labels = {
    nuevo:'Nuevo', programado:'Programado', cambio:'Cambió el pedido', verificar:'Por verificar',
    preparacion:'En preparación', cancelado:'Cancelado', fallido:'Fallido', listo:'Listo',
    rechazado:'Rechazado', entregado:'Entregado', concluido:'Concluido', registrado:'Por conciliar'
  };
  const actions = {
    aceptar:'Aceptar pedido', rechazar:'Rechazar pedido', listo:'Marcar como listo', cancelar:'Cancelar pedido',
    verificar:'Verificar resultado', registrar:'Registrar venta pendiente', asociar:'Relacionar producto',
    desasociar:'Quitar relación', precio:'Actualizar precio', agotar:'Agotar por 1 hora',
    disponible:'Volver a ofrecer', pausar:'Pausar 15 minutos', reanudar:'Terminar la pausa',
    autorizar:'Verificar cuenta en Uber'
  };
  const help = {
    aceptar:'Al confirmar, la tienda se compromete a preparar este pedido.',
    rechazar:'Se enviará el motivo a Uber. Revisa después el estado en Uber Eats Orders.',
    listo:'Confirma que el pedido está completo y empacado para recoger.',
    cancelar:'La solicitud irá a Uber. Espera el aviso de cancelación antes de darla por hecha.',
    registrar:'Se descontarán productos y empaques una sola vez. Quedará por conciliar, sin efectivo en caja. Comprueba que nadie lo capturó a mano.',
    verificar:'Se consultará el resultado pendiente sin repetir la acción.',
    asociar:'Esta relación se guarda solo en Jacaranda. Revisa el tamaño y la presentación.',
    desasociar:'Se quitará la relación local. Los pedidos con este artículo requerirán revisión.',
    precio:'Cambia solo el precio de esta presentación en Uber Eats.',
    agotar:'Esta presentación dejará de ofrecerse por una hora. Revisa las existencias antes de que termine.',
    disponible:'Esta presentación volverá a estar disponible para recibir pedidos.',
    pausar:'Uber dejará de recibir pedidos para la tienda durante 15 minutos.',
    reanudar:'La tienda volverá a recibir pedidos si su horario lo permite.',
    autorizar:'Se abrirá Uber para verificar la sucursal. Regresa a Caja para consultar el resultado. La tienda seguirá sin vincularse.'
  };
  let session = 0, view = 0, profile = null, channel = '', page = 'pedidos';
  let connection = null, timer, expiry, busy = false, current = null, demo = false, last = null;
  let alertIds = new Set(), refreshView;
  let storeSignal = null, storeNotice = '', menuSignal = null;
  function el(tag, css, text) {
    const node = document.createElement(tag);
    if (css) node.className = css;
    if (text != null) node.textContent = String(text);
    return node;
  }
  const row = (...children) => {
    const box = el('div', 'ue-row');
    box.append(...children);
    return box;
  };
  const sub = text => el('p', 'ue-sub', text);
  const title = text => el('h3', '', text);
  const flag = (text, warning = false) => el('div', warning ? 'ue-note ue-warn' : 'ue-note', text);
  function button(text, click, css = '') {
    const b = el('button', 'ue-btn ' + css, text);
    b.type = 'button';
    b.addEventListener('click', () => { if (!busy && !b.disabled) click(); });
    return b;
  }
  const eligible = () => typeof TOKEN !== 'undefined' && TOKEN && _currentUser &&
    _currentUser.permisos_modulos && _currentUser.permisos_modulos.pos === 'editar' && !moduloDesactivado('pos');
  function active(key) {
    return profile && session === key && profile.version === _versionSesion && eligible() && profile.id === _currentUser.id;
  }
  async function request(path, payload) {
    const key = session;
    if (!active(key) || offline() || demo) throw new Error('Vuelve a abrir el panel con conexión.');
    const url = path === '/preparacion' ? '/uber-eats/preparacion' : root + path;
    const data = await api(payload ? 'POST' : 'GET', url, payload || null, false, {}, profile.version,
      {silenciosa:true, timeoutMs:payload ? 35000 : 18000});
    if (!active(key)) throw new Error('La sesión cambió.');
    return data;
  }
  function mode(value) {
    channel = value;
    const enabled = profile && (profile.admin || (connection && connection.pedidos));
    byId('ue-entrada').hidden = !(enabled && value === 'uber_eats');
    byId('ue-desde-listas').hidden = !(profile && profile.admin);
    const live = connection && connection.pedidos;
    byId('ue-resumen').textContent = live ? 'Revisa la bandeja antes de capturar a mano.' :
      (connection && connection.consulta ? 'Solo consulta' : 'El ticket de abajo es manual.');
    byId('ue-abrir').textContent = live ? 'Abrir pedidos' : 'Pedidos y menú';
  }
  function clear() {
    ++view;
    current = null;
    demo = false;
    clearTimeout(expiry);
    body.replaceChildren();
    notice.replaceChildren();
    tabs.replaceChildren();
    refreshView = null;
  }
  function close() {
    if (panel.open) panel.close();
    clear();
    document.body.classList.remove('ue-open');
  }
  function reset() {
    ++session;
    clearTimeout(timer);
    profile = connection = last = null;
    storeSignal = menuSignal = null;
    storeNotice = '';
    alertIds = new Set();
    busy = false;
    byId('ue-cerrar').disabled = false;
    banner.hidden = true;
    byId('ue-aviso').textContent = '';
    close();
    mode('');
  }
  function start() {
    reset();
    if (!eligible()) return;
    profile = {id:_currentUser.id, version:_versionSesion, admin:esAdminActual()};
    mode(_posCanal);
    probe();
  }
  function bannerText(text) {
    byId('ue-aviso').textContent = text;
    banner.hidden = !text;
  }
  async function probe() {
    const key = session;
    clearTimeout(timer);
    if (!active(key) || offline()) return;
    try {
      const info = await request('/estado');
      if (!active(key)) return;
      connection = info;
      mode(channel);
      if (info.pedidos) poll();
      else bannerText(info.desvinculada ? 'Uber informó una desvinculación. Revisa Uber Eats Orders.' : '');
    } catch (e) {
      if (!active(key) || e.status === 403) return;
      if (connection && connection.pedidos) bannerText('Revisa Uber Eats Orders. No se pudo actualizar la bandeja.');
      timer = setTimeout(probe, 60000);
    }
  }
  function updated(data) {
    const urgent = data.pedidos.filter(r => ['cancelado','fallido','cambio'].includes(r.estado) &&
      (!last || !last.pedidos.some(prev => prev.id === r.id && prev.evento === r.evento)));
    for (const r of urgent) alertIds.add(r.id);
    alertIds = new Set([...alertIds].filter(id => data.pedidos.some(r => r.id === id)));
    last = data;
    const messages = [];
    if (alertIds.size) messages.push('Revisa cambios o cancelaciones antes de entregar.');
    else if (data.activos) messages.push(data.activos + (data.activos === 1 ? ' pedido en curso' : ' pedidos en curso'));
    if (storeNotice) messages.push(storeNotice);
    if (profile.admin && data.aviso_menu && data.aviso_menu !== menuSignal) messages.push('Uber solicita revisar el menú.');
    const text = messages.length ? 'Uber Eats · ' + messages.join(' · ') : '';
    bannerText(text);
    if (!panel.open || demo || busy || (current && current.pending)) return;
    if (current && current.id) {
      const row = data.pedidos.find(r => r.id === current.id);
      if (!row || row.evento !== current.evento) {
        const id = current.id;
        stale('El pedido cambió. Detén la entrega y revisa los avisos.', () => order(id));
      }
    } else if (page === 'pedidos' && !current && refreshView) {
      refreshView(data);
    }
    if (page !== 'pedidos' && text) notice.textContent = text;
  }
  let pollGeneration = 0;
  async function poll() {
    const key = session, id = ++pollGeneration;
    clearTimeout(timer);
    if (!active(key) || !connection || !connection.pedidos || offline()) return;
    try {
      const data = await request('/pedidos');
      if (id !== pollGeneration || !active(key) || offline()) return;
      updated(data);
      if (data.aviso_tienda && data.aviso_tienda !== storeSignal) {
        try {
          const store = await request('/tienda');
          if (id !== pollGeneration || !active(key) || offline()) return;
          storeSignal = data.aviso_tienda;
          storeNotice = store.status === 'OFFLINE' ? 'Tienda en pausa.' : '';
        } catch (e) {
          if (id !== pollGeneration || !active(key) || offline()) return;
          storeNotice = 'Comprueba la disponibilidad en Uber Eats Orders.';
        }
        updated(data);
      }
    } catch (e) {
      if (id !== pollGeneration || !active(key)) return;
      bannerText('Sin actualización de Uber Eats. Revisa Uber Eats Orders.');
      if (panel.open && !busy) stale('No se pudo actualizar. Revisa Uber Eats Orders antes de continuar.', open);
      if (e.status === 403) {
        connection = null;
        mode(channel);
        timer = setTimeout(probe, 60000);
        return;
      }
    }
    if (id === pollGeneration && active(key) && !offline()) timer = setTimeout(poll, 15000);
  }
  function stale(message, reload) {
    clear();
    showTabs();
    body.append(flag(message, true), button('Volver a consultar', reload, 'ue-solid'));
  }
  function showTabs() {
    tabs.replaceChildren();
    for (const [code, label] of [['pedidos','Pedidos'], ['menu','Menú'], ['conexion','Conexión']]) {
      if (code !== 'pedidos' && !profile.admin) continue;
      const b = button(label, () => show(code));
      b.setAttribute('aria-pressed', String(page === code));
      tabs.append(b);
    }
    tabs.hidden = tabs.childElementCount < 2;
  }
  function prepare(section) {
    clear();
    page = section;
    showTabs();
    body.scrollTop = 0;
    body.focus({preventScroll:true});
    return view;
  }
  function fresh(id) {
    return id === view && panel.open && active(session);
  }
  async function loadData(key, path, render, retry) {
    body.replaceChildren(sub('Consultando…'));
    try {
      const data = await request(path);
      if (fresh(key)) {
        body.replaceChildren();
        render(data);
      }
    } catch (error) {
      if (fresh(key)) stale(error.detail && typeof error.detail === 'string' ? error.detail :
        'No se pudo consultar. Revisa la conexión antes de continuar.', retry);
    }
  }
  function open() {
    if (!active(session) || busy) return;
    if (byId('modal-uber-preparacion').classList.contains('on')) cerrarModal('modal-uber-preparacion');
    if (!panel.open) panel.showModal();
    document.body.classList.add('ue-open');
    const key = prepare('pedidos');
    loadData(key, '/estado', info => {
      connection = info;
      mode(channel);
      show('pedidos');
      if (info.pedidos) poll();
    }, open);
  }
  function show(tab) {
    if (!connection) return open();
    const key = prepare(tab);
    if (tab === 'conexion') return account();
    if (tab === 'menu' && profile.admin) {
      if (!connection.consulta) return loadData(key, '/preparacion', data => localMenu(data.catalogo), () => show(tab));
      return loadData(key, '/menu', liveMenu, () => show(tab));
    }
    if (!connection.pedidos && !connection.consulta) {
      body.append(title('Pedidos de Uber deshabilitados'), sub('Las ventas manuales de caja funcionan como siempre.'));
      if (connection.desvinculada) return body.append(flag('Uber informó una desvinculación. Revisa Uber Eats Orders.', true));
      if (profile.admin && connection.modo === 'off') {
        const card = el('section','ue-card ue-practice');
        card.append(el('strong','','Pedido de ejemplo'), sub('Practica cómo revisar instrucciones, aceptar, marcar listo o indicar un motivo de rechazo.'),
          button('Ensayar un pedido', exercise, 'ue-solid'));
        body.append(card);
      }
      if (profile.admin) body.append(button('Revisar el catálogo de caja', () => show('menu')));
      return;
    }
    loadData(key, '/pedidos', data => { refreshView = inbox; inbox(data); }, () => show(tab));
  }

  function inbox(data) {
    if (current || demo || busy) return;
    const previous = body.querySelector('[data-ue-list]');
    if (previous && previous.dataset.ueList === JSON.stringify(data.pedidos)) return;
    const list = el('div', 'ue-list');
    list.dataset.ueList = JSON.stringify(data.pedidos);
    for (const r of data.pedidos) {
      const b = button('', () => order(r.id), 'ue-order');
      const left = el('div');
      left.append(el('strong', '', 'Pedido ' + r.id.slice(0, 8)), sub(date(r.recibido)));
      b.append(left, el('span', ['cancelado','fallido','cambio','verificar'].includes(r.estado) ?
        'ue-pill ue-danger' : 'ue-pill', labels[r.estado] || 'Revisar'));
      if (alertIds.has(r.id)) list.prepend(b);
      else list.append(b);
    }
    body.replaceChildren(row(title('Pedidos recientes'), button('Actualizar', () => show('pedidos'))));
    if (!connection.pedidos) body.append(flag('Solo consulta. Se requiere autorización para atender pedidos.'));
    if (alertIds.size) body.append(flag('Revisa los cambios y cancelaciones antes de preparar o entregar.', true));
    if (!data.pedidos.length) list.append(sub('No hay avisos de pedidos recientes.'));
    body.append(list);
  }
  function order(id) {
    const key = prepare('pedidos');
    current = {id, pending:true};
    loadData(key, '/pedidos/' + encodeURIComponent(id), info => {
      alertIds.delete(id);
      renderOrder(info);
      expiry = setTimeout(() => {
        if (fresh(key) && !busy) stale('Actualiza el pedido para revisar si cambió.', () => order(id));
      }, 115000);
    }, () => order(id));
  }
  function exercise() {
    if (connection.modo !== 'off' || !profile.admin) return;
    prepare('pedidos');
    demo = true;
    renderOrder({
      numero:'PRUEBA', estado:'nuevo', total:'90.00', articulos:[
        {nombre:'Brownie individual', cantidad:2, notas:['En empaques separados.'], alergias:['Alergia a la nuez.']}
      ], notas:['Incluir servilletas.'], acciones:['aceptar','rechazar'], alertas:[]
    });
  }
  function simulate(verb) {
    if (!demo || !['aceptar','listo','cancelar','rechazar'].includes(verb)) return;
    const state = {aceptar:'preparacion', listo:'listo', cancelar:'cancelado', rechazar:'rechazado'}[verb];
    renderOrder({...current, estado:state, acciones:verb === 'aceptar' ? ['listo','cancelar'] : []});
  }
  function renderOrder(info) {
    current = info;
    body.replaceChildren();
    body.scrollTop = 0;
    const back = button(demo ? 'Salir del ensayo' : 'Volver a pedidos', () => show('pedidos'));
    const sheet = el('section', 'ue-sheet');
    if (demo) sheet.append(flag('Ensayo · Sin envíos a Uber ni cambios en caja o inventario.'));
    sheet.append(row(title('Pedido ' + (info.numero || info.id.slice(0,8))),
      el('strong','ue-pill', labels[info.estado] || 'Revisar')));
    if (info.hora) sheet.append(el('p','ue-time',(info.programado ? 'Programado · ' : 'Hora prevista · ') + date(info.hora)));
    if (info.limite && info.acciones.some(v => v === 'aceptar' || v === 'rechazar')) {
      sheet.append(sub('Revisar antes de ' + date(info.limite) + ' · Hora de la CDMX'));
    }
    for (const alert of info.alertas) sheet.append(flag(alert, true));
    for (const item of info.articulos) {
      const line = el('div','ue-item');
      line.append(el('strong', '', item.cantidad + ' × ' + item.nombre));
      for (const allergy of item.alergias) line.append(flag('Aviso de alergia · ' + allergy, true));
      for (const note of item.notas) line.append(el('p','ue-instruction',note));
      sheet.append(line);
    }
    if (info.notas.length) sheet.append(el('strong','','Instrucciones del pedido'));
    for (const note of info.notas) sheet.append(el('p','ue-instruction',note));
    if (info.total != null) sheet.append(row(el('strong','','Total en Uber Eats'), el('strong','','$' + info.total + ' MXN')));
    if (info.folio) sheet.append(sub('Folio en caja · ' + info.folio));
    body.append(sheet);
    if (info.acciones.length) {
      const choices = el('div', 'ue-actions');
      for (const verb of info.acciones) {
        const css = ['cancelar','rechazar'].includes(verb) ? 'ue-danger' : 'ue-solid';
        choices.append(button(actions[verb], () => confirmStep(verb, 'Pedido ' + info.numero +
          (info.total ? ' · $' + info.total + ' MXN' : ''), {path:'/pedidos/' + info.id, revision:info.revision},
          () => renderOrder(info)), css));
      }
      body.append(choices);
    } else if (demo) {
      body.append(title('Ensayo terminado'), sub('El ejemplo se borra al salir.'), button('Volver a practicar', exercise, 'ue-solid'));
    }
    const footer = row(back);
    if (!demo && !['cancelado','fallido','rechazado'].includes(info.estado)) {
      if (info.articulos.length && ['preparacion','listo'].includes(info.estado)) {
        footer.append(button('Imprimir comanda', () => window.print()));
      }
      footer.append(button('Actualizar', () => order(info.id)));
    }
    body.append(footer);
  }
  function account() {
    const descriptions = {
      off:'Las funciones de tienda están deshabilitadas. El aviso de privacidad y la dirección de regreso no dan acceso a los pedidos.',
      authorize:'Solo se puede comprobar la cuenta del comercio. La vinculación de la tienda requiere otro paso.',
      review:'Puedes consultar el menú y revisar las relaciones de productos en Jacaranda.',
      operate:'Las operaciones disponibles dependen de los permisos de tu cuenta y la configuración de la sucursal.'
    };
    body.append(title('Conexión de la tienda'), sub(descriptions[connection.modo]));
    const checks = el('div','ue-card ue-access');
    for (const [name, ok] of [['Atender pedidos',connection.pedidos],['Cambiar menú y disponibilidad',connection.menu],
      ['Registrar ventas pendientes',connection.ventas]]) {
      checks.append(row(el('span','',name), el('strong','ue-pill',ok ? 'Habilitado' : 'Deshabilitado')));
    }
    body.append(checks);
    if (connection.verificada) body.append(flag('Cuenta verificada el ' + date(connection.verificada) + '.'));
    else if (connection.autorizar) body.append(button(actions.autorizar, () => confirmStep('autorizar', 'Cuenta del comercio',
      {path:'/autorizar'}, () => show('conexion')), 'ue-solid'));
    const link = el('a','ue-link','Aviso de privacidad');
    link.href = 'https://web-production-b51486.up.railway.app/aviso-de-privacidad';
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    body.append(row(button('Actualizar estado', () => {
      const key = prepare('conexion');
      loadData(key, '/estado', data => { connection = data; mode(channel); account(); }, open);
    }), link));
  }
  function option(value, label) {
    const opt = el('option','',label);
    opt.value = String(value);
    return opt;
  }
  function finder(items, draw, filters) {
    const search = el('input','ue-field');
    search.type = 'search';
    search.placeholder = 'Buscar producto o presentación';
    search.setAttribute('aria-label',search.placeholder);
    const select = el('select','ue-field');
    select.setAttribute('aria-label','Filtrar productos');
    for (const [label] of filters) select.append(option(select.length,label));
    const list = el('div','ue-list');
    const counter = sub('');
    counter.setAttribute('role','status');
    let count = 25;
    const normalize = t => t.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'');
    const refresh = () => {
      const term = normalize(search.value.trim());
      const matches = items.filter(p => filters[select.selectedIndex][1](p) &&
        normalize(p.nombre + ' ' + (p.presentacion || '') + ' ' + (p.id || '')).includes(term));
      list.replaceChildren();
      counter.textContent = matches.length === 1 ? '1 presentación' : matches.length + ' presentaciones';
      for (const p of matches.slice(0,count)) list.append(draw(p));
      if (matches.length > count) list.append(button('Mostrar más', () => { count += 25; refresh(); }));
    };
    search.addEventListener('input',refresh);
    select.addEventListener('change',refresh);
    const fields = el('div','ue-filters');
    fields.append(search,select);
    body.append(fields,counter,list);
    refresh();
  }
  function localMenu(catalog) {
    const items = catalog.productos;
    const soldOut = items.filter(p => p.con_precio && p.sin_stock).length;
    body.append(title('Catálogo de caja'), sub('Estos son los precios de Jacaranda para Uber Eats. No se publicará ningún producto desde esta vista.'));
    const metrics = el('div','ue-metrics');
    for (const [value,label] of [[catalog.con_precio - soldOut,'Con precio y stock'],[soldOut,'Agotados con precio'],[catalog.sin_precio,'Sin precio']]) {
      const metric = el('div');
      metric.append(el('strong','',value),el('span','',label));
      metrics.append(metric);
    }
    body.append(metrics);
    finder(items, p => {
      const name = el('div');
      name.append(el('strong','',p.nombre), sub([p.presentacion, p.sin_stock ? 'Agotado' : 'Con existencias'].filter(Boolean).join(' · ')));
      const item = row(name,el('strong',p.con_precio ? '' : 'ue-muted',amount(p.precio_centavos)));
      item.classList.add('ue-product');
      return item;
    }, [['Todos',() => true],['Con precio y stock',p => p.con_precio && !p.sin_stock],
      ['Agotados con precio',p => p.con_precio && p.sin_stock],['Sin precio',p => !p.con_precio]]);
  }

  function liveMenu(data) {
    current = data;
    const key = view;
    expiry = setTimeout(() => {
      if (fresh(key) && !busy) stale('Actualiza el menú para revisar precios y existencias.', () => show('menu'));
    }, 115000);
    const online = data.tienda.status === 'ONLINE';
    storeSignal = last && last.aviso_tienda;
    menuSignal = last && last.aviso_menu;
    storeNotice = online ? '' : 'Tienda en pausa.';
    const store = row(title(online ? 'Tienda en línea' : 'Tienda en pausa'), button('Actualizar', () => show('menu')));
    const back = () => show('menu');
    function action(verb, summary, args = {}) {
      return button(actions[verb], () => confirmStep(verb, summary, {path:'/menu', revision:data.revision, ...args}, back),
        ['pausar','desasociar'].includes(verb) ? 'ue-danger' : '');
    }
    body.append(store);
    if (data.por_revisar) {
      body.append(flag('Hay un cambio sin confirmar. Comprueba el resultado antes de continuar.', true),
        action('verificar',actions[data.por_revisar]));
    } else if (connection.menu && (online || data.tienda.pausa_propia)) {
      body.append(action(online ? 'pausar' : 'reanudar', 'Disponibilidad de la tienda en Uber Eats'));
    } else if (!connection.menu) body.append(flag('Solo puedes revisar las relaciones de Jacaranda. Los cambios en Uber están deshabilitados.'));
    function label(p) {
      return [p.nombre, p.presentacion, amount(p.precio), p.disponible ? '' : 'Revisar existencias'].filter(Boolean).join(' · ');
    }
    const mapped = new Set(data.articulos.map(it => it.producto));
    const products = new Map(data.locales.map(p => [p.id,p]));
    finder(data.articulos, item => {
      const card = el('section','ue-card');
      card.append(row(el('strong','',item.nombre), el('strong','',amount(item.precio))),
        sub('Uber Eats · ' + item.id + (item.agotado ? ' · Agotado' : '')));
      const p = products.get(item.producto);
      const summary = item.nombre + ' · ' + item.id + (p ? '\nCaja · ' + label(p) : '');
      const args = {articulo:item.id, producto_id:item.producto};
      const controls = el('div','ue-actions');
      if (p) card.append(sub('Caja · ' + label(p)));
      if (item.restringido) card.append(sub('Revisar en Uber Eats Orders. Este artículo tiene condiciones especiales.'));
      if (item.producto && !data.por_revisar) controls.append(action('desasociar',summary,args));
      if (data.por_revisar || item.restringido) {
        if (controls.childElementCount) card.append(controls);
        return card;
      }
      if (!item.confirmado) {
        const select = el('select','ue-field');
        select.setAttribute('aria-label','Producto de caja para ' + item.nombre);
        select.append(option('', 'Elige la presentación de caja'));
        for (const local of data.locales) {
          if (local.pieza && local.precio && (item.producto ? local.id === item.producto : !mapped.has(local.id))) {
            select.append(option(local.id,label(local)));
          }
        }
        const link = button(actions.asociar, () => {
          const target = products.get(Number(select.value));
          if (!target) return;
          confirmStep('asociar',item.nombre + ' · ' + item.id + '\nCaja · ' + label(target),
            {path:'/menu', revision:data.revision, articulo:item.id, producto_id:target.id}, back);
        },'ue-solid');
        link.disabled = true;
        select.addEventListener('change', () => { link.disabled = !select.value; });
        card.append(select);
        controls.append(link);
      } else if (p && connection.menu) {
        if (p.precio && p.precio !== item.precio) controls.append(action('precio',summary + '\n' + amount(item.precio) + ' → ' + amount(p.precio),args));
        if (!item.agotado) controls.append(action('agotar',summary,args));
        else if (item.pausa_propia && p.disponible && p.precio === item.precio) controls.append(action('disponible',summary,args));
      }
      if (controls.childElementCount) card.append(controls);
      return card;
    }, [['Todos',() => true],['Por relacionar',p => !p.confirmado],['Agotados',p => p.agotado],['Revisar en Uber',p => p.restringido]]);
  }
  function confirmStep(verb, summary, args, back) {
    if (busy || !fresh(view)) return;
    const key = view, practice = demo;
    const reason = ['rechazar','cancelar'].includes(verb);
    notice.replaceChildren();
    body.replaceChildren();
    body.scrollTop = 0;
    body.append(title((demo ? 'Ensayo · ' : '') + actions[verb]), el('strong','ue-instruction',summary));
    if (demo) body.append(flag('Solo cambiará el ejemplo en pantalla. No se enviará nada a Uber.'));
    else body.append(sub(help[verb]));
    const select = el('select','ue-field');
    if (reason) {
      select.setAttribute('aria-label','Motivo');
      select.append(option('', 'Selecciona un motivo'));
      for (const [k,v] of Object.entries(connection.motivos)) select.append(option(k,v));
      body.append(select);
    }
    const check = el('input');
    check.type = 'checkbox';
    const label = el('label','ue-check');
    const review = verb === 'registrar' ? 'Comprobé que esta venta no se capturó a mano y revisé el importe.' :
      (verb === 'aceptar' || verb === 'listo' ? 'Revisé los productos, las alergias y las instrucciones con cocina.' :
      'Revisé los datos y confirmo esta acción.');
    label.append(check, el('span','',review));
    const confirm = button(demo ? 'Confirmar ensayo' : 'Confirmar', () => {
      if (!fresh(key) || practice !== demo || !check.checked || (reason && !select.value)) return;
      if (practice) return simulate(verb);
      submit(verb,args,reason ? select.value : null);
    }, reason || verb === 'pausar' ? 'ue-solid ue-danger' : 'ue-solid');
    const validate = () => { confirm.disabled = !check.checked || (reason && !select.value); };
    check.addEventListener('change', validate);
    select.addEventListener('change', validate);
    validate();
    body.append(label, row(button('Volver sin cambios',back), confirm));
    body.focus({preventScroll:true});
  }
  function feedback(data) {
    if (data.estado === 'por_conciliar') return 'Venta por conciliar · ' + data.folio + '. Sin cobro en caja.';
    if (data.estado === 'asociado' || data.estado === 'desasociado') return 'Relación actualizada en caja.';
    if (data.estado === 'confirmada') return data.repetida ? 'La acción ya se había registrado.' : 'Acción confirmada.';
    if (data.estado === 'esperando_aviso') return 'Cancelación solicitada. Espera el aviso de Uber antes de darla por hecha.';
    if (data.estado === 'rechazada') return 'La operación no fue aceptada. Revisa Uber Eats Orders.';
    return 'Resultado pendiente. No repitas la acción. Consulta Uber Eats Orders.';
  }
  async function submit(verb, args, reason) {
    if (demo || busy || !active(session) || !current && verb !== 'autorizar') return;
    const key = view, owner = session, path = args.path, id = current && current.id;
    busy = true;
    ++pollGeneration;
    clearTimeout(timer);
    clearTimeout(expiry);
    body.replaceChildren(sub('Comprobando la información…'));
    byId('ue-cerrar').disabled = true;
    try {
      const data = {confirmado:true};
      if (verb !== 'autorizar') {
        Object.assign(data,{solicitud:crypto.randomUUID(), accion:verb, revision:args.revision});
        if (args.articulo) Object.assign(data,{articulo:args.articulo, producto_id:args.producto_id});
        if (reason) data.motivo = reason;
      }
      const result = await request(path, data);
      if (!fresh(key)) return;
      if (verb === 'autorizar') {
        if (!/^https:\/\/web-production-b51486\.up\.railway\.app\/uber-eats\/oauth\/inicio\?solicitud=[a-zA-Z0-9_-]{43}$/.test(result.url)) {
          throw new Error('Regreso no reconocido.');
        }
        window.location.assign(result.url);
        return;
      }
      busy = false;
      if (id) order(id);
      else show('menu');
      notice.textContent = feedback(result);
      if (result.estado === 'por_conciliar') {
        // El POST ya invalidó la caché. Recargar el catálogo sin tocar el ticket en curso.
        const refresh = byId('cafeteria').classList.contains('on') ? cargarCafeteriaProductos : cargarPOSProductos;
        const next = view;
        refresh().then(ok => {
          if (!ok && fresh(next)) notice.textContent += ' Actualiza las existencias antes de vender.';
        }).catch(() => {
          if (fresh(next)) notice.textContent += ' Actualiza las existencias antes de vender.';
        });
      }
    } catch (e) {
      if (!fresh(key)) return;
      const text = e.status >= 400 && e.status < 500 && typeof e.detail === 'string' ? e.detail :
        'No hay confirmación. Revisa el estado en Uber Eats Orders antes de continuar. No repitas la acción.';
      stale(text, id ? () => order(id) : () => show(page));
    } finally {
      if (active(owner) && panel.open) {
        busy = false;
        byId('ue-cerrar').disabled = false;
        if (offline()) suspend();
        if (connection && connection.pedidos) poll();
      }
    }
  }
  function suspend() {
    ++pollGeneration;
    clearTimeout(timer);
    if (profile && connection && connection.pedidos) bannerText('Sin actualización de Uber Eats. Antes de entregar, revisa los pedidos.');
    if (panel.open && !busy && !demo) stale('Vuelve a consultar para ver los datos actuales del pedido y la tienda.', open);
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) suspend();
    else if (profile && !busy && !demo) probe();
  });
  window.addEventListener('offline',suspend);
  window.addEventListener('online',() => { if (profile && !busy && !demo) probe(); });
  document.querySelectorAll('[data-ue-open]').forEach(b => b.addEventListener('click',open));
  byId('ue-cerrar').addEventListener('click',() => { if (!busy) close(); });
  panel.addEventListener('cancel',e => { e.preventDefault(); if (!busy) close(); });
  window.UberCaja = {start, reset, mode};
  if (typeof _currentUser !== 'undefined' && _currentUser) start();
})();
