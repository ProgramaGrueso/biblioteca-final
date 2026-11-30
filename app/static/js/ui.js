/* Utilidades globales de UI/UX alineadas a SIGECQ (RT-12, RT-15, RT-16):
 * - Modal de confirmación con consecuencias (sin cierre por Escape ni backdrop)
 * - Modales de formulario seguros (solo cierran con Cancelar o guardado)
 * - Prevención de doble envío en formularios POST
 * - Avisos flash cerrables + autocierre para mensajes ok
 * - Sidebar móvil con backdrop y aria-expanded
 * - Filtros por pestaña y texto en tablas
 * - Atajo "/" para enfocar buscador y tema claro/oscuro persistido
 */
(function () {
  // 1. Tema claro / oscuro
  const raiz = document.documentElement;
  const guardado = localStorage.getItem('biblio_tema');
  if (guardado === 'oscuro') raiz.setAttribute('data-tema', 'oscuro');

  const btnTema = document.getElementById('btn-tema');
  if (btnTema) {
    const syncTema = () => {
      const oscuro = raiz.getAttribute('data-tema') === 'oscuro';
      btnTema.textContent = oscuro ? '☀' : '☾';
      btnTema.title = oscuro ? 'Cambiar a tema claro' : 'Cambiar a tema oscuro';
      btnTema.setAttribute('aria-pressed', oscuro ? 'true' : 'false');
    };
    syncTema();
    btnTema.addEventListener('click', function () {
      const oscuro = raiz.getAttribute('data-tema') === 'oscuro';
      if (oscuro) {
        raiz.removeAttribute('data-tema');
        localStorage.setItem('biblio_tema', 'claro');
      } else {
        raiz.setAttribute('data-tema', 'oscuro');
        localStorage.setItem('biblio_tema', 'oscuro');
      }
      syncTema();
    });
  }

  // 2. Sidebar móvil con backdrop y aria-expanded
  const sidebar = document.getElementById('sidebar');
  const hamburguesa = document.querySelector('.hamburguesa');
  let backdrop = document.getElementById('sidebar-backdrop');
  if (sidebar && !backdrop) {
    backdrop = document.createElement('div');
    backdrop.id = 'sidebar-backdrop';
    backdrop.className = 'sidebar-backdrop';
    backdrop.hidden = true;
    document.body.appendChild(backdrop);
  }
  function setSidebar(abierto) {
    if (!sidebar) return;
    sidebar.classList.toggle('abierta', abierto);
    if (backdrop) backdrop.hidden = !abierto;
    if (hamburguesa) hamburguesa.setAttribute('aria-expanded', abierto ? 'true' : 'false');
  }
  const esEscritorio = window.matchMedia('(min-width: 761px)');
  if (hamburguesa) {
    // Escritorio: oculta/muestra el menú y lo recuerda; móvil: cajón con fondo.
    hamburguesa.setAttribute('aria-expanded', raiz.classList.contains('menu-oculto') ? 'false' : 'true');
    hamburguesa.addEventListener('click', function () {
      if (esEscritorio.matches) {
        const oculto = raiz.classList.toggle('menu-oculto');
        hamburguesa.setAttribute('aria-expanded', oculto ? 'false' : 'true');
        try { localStorage.setItem('menuOculto', oculto ? '1' : '0'); } catch (e) { /* sin almacenamiento */ }
      } else {
        setSidebar(!sidebar.classList.contains('abierta'));
      }
    });
  }
  if (backdrop) backdrop.addEventListener('click', function () { setSidebar(false); });

  // 3. Modales seguros <dialog> (SIGECQ RT-15: impedir cierre por Escape o clic en fondo)
  document.querySelectorAll('dialog.modal-seguro').forEach(function (dlg) {
    dlg.addEventListener('cancel', function (e) { e.preventDefault(); });
  });
  document.querySelectorAll('[data-abrir-modal]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      const dlg = document.getElementById(btn.dataset.abrirModal);
      if (dlg && typeof dlg.showModal === 'function') dlg.showModal();
    });
  });
  document.querySelectorAll('[data-cerrar-modal]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      const dlg = btn.closest('dialog');
      if (dlg) dlg.close();
    });
  });

  // 4. Confirmación con consecuencias (SIGECQ RT-16)
  const dlgConfirm = document.getElementById('modal-confirmacion');
  const txtConfirmTitulo = document.getElementById('confirm-titulo');
  const txtConfirmDetalle = document.getElementById('confirm-detalle');
  const btnConfirmAceptar = document.getElementById('confirm-aceptar');
  const btnConfirmCancelar = document.getElementById('confirm-cancelar');
  let formPendiente = null;

  if (dlgConfirm) {
    dlgConfirm.addEventListener('cancel', function (e) { e.preventDefault(); });
    if (btnConfirmCancelar) {
      btnConfirmCancelar.addEventListener('click', function () {
        formPendiente = null;
        dlgConfirm.close();
      });
    }
    if (btnConfirmAceptar) {
      btnConfirmAceptar.addEventListener('click', function () {
        if (!formPendiente) { dlgConfirm.close(); return; }
        const f = formPendiente;
        formPendiente = null;
        f.dataset.confirmado = '1';
        f.querySelectorAll('button[type="submit"], button:not([type])').forEach(function (b) {
          b.disabled = true;
          b.classList.add('cargando');
        });
        dlgConfirm.close();
        f.submit();
      });
    }
  }

  document.addEventListener('submit', function (e) {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    let msg = form.dataset.confirmar;
    let titulo = form.dataset.confirmarTitulo || 'Confirmar operación';
    if (!msg && form.dataset.confirmarBaja) {
      const sel = form.querySelector('select[name="estado"]');
      if (sel && sel.value === 'baja') {
        msg = form.dataset.confirmarBaja;
        titulo = 'Confirmar baja de ejemplar';
      }
    }
    if (msg && form.dataset.confirmado !== '1' && dlgConfirm && typeof dlgConfirm.showModal === 'function') {
      e.preventDefault();
      formPendiente = form;
      if (txtConfirmTitulo) txtConfirmTitulo.textContent = titulo;
      if (txtConfirmDetalle) txtConfirmDetalle.textContent = msg;
      dlgConfirm.showModal();
      return;
    }
    // SIGECQ RT-12: evitar doble envío accidental en formularios POST
    if ((form.method || '').toLowerCase() === 'post' && !form.dataset.sinBloqueo) {
      const botones = form.querySelectorAll('button[type="submit"], button:not([type])');
      botones.forEach(function (b) {
        if (!b.disabled) {
          b.disabled = true;
          b.classList.add('cargando');
        }
      });
    }
  });

  // 5. Avisos flash cerrables (autocierre suave para aviso-ok)
  document.querySelectorAll('.avisos .aviso').forEach(function (aviso) {
    const cerrar = document.createElement('button');
    cerrar.type = 'button';
    cerrar.className = 'aviso-cerrar';
    cerrar.setAttribute('aria-label', 'Cerrar aviso');
    cerrar.textContent = '×';
    cerrar.addEventListener('click', function () { aviso.remove(); });
    aviso.appendChild(cerrar);
    if (aviso.classList.contains('aviso-ok')) {
      setTimeout(function () { aviso.classList.add('aviso-oculto'); setTimeout(function () { aviso.remove(); }, 300); }, 6000);
    }
  });

  // 6. Pestañas y filtro rápido de tablas (ej. Préstamos)
  document.querySelectorAll('[data-tabla-filtro]').forEach(function (contenedor) {
    const tabla = document.getElementById(contenedor.dataset.tablaFiltro);
    if (!tabla) return;
    const filas = Array.from(tabla.querySelectorAll('tbody tr'));
    const botones = Array.from(contenedor.querySelectorAll('[data-tab-estado]'));
    const buscador = contenedor.querySelector('[data-buscar-tabla]');
    const contador = contenedor.querySelector('[data-contador-tabla]');
    let estadoActivo = 'todos';

    function aplicar() {
      const q = (buscador ? buscador.value : '').trim().toLowerCase();
      let visibles = 0;
      filas.forEach(function (tr) {
        const est = tr.dataset.estado || '';
        const okEstado = estadoActivo === 'todos' || est === estadoActivo;
        const okTexto = !q || tr.textContent.toLowerCase().includes(q);
        const ver = okEstado && okTexto;
        tr.hidden = !ver;
        if (ver) visibles++;
      });
      if (contador) contador.textContent = visibles + ' mostrado' + (visibles === 1 ? '' : 's');
    }

    botones.forEach(function (b) {
      b.addEventListener('click', function () {
        estadoActivo = b.dataset.tabEstado;
        botones.forEach(function (x) { x.classList.toggle('tab-activa', x === b); });
        aplicar();
      });
    });
    if (buscador) buscador.addEventListener('input', aplicar);
  });

  // 7. Atajo "/" para enfocar buscador principal
  document.addEventListener('keydown', function (e) {
    if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes((document.activeElement || {}).tagName)) {
      const campo = document.querySelector('input[type="search"], input[data-buscar-tabla]');
      if (campo) { e.preventDefault(); campo.focus(); }
    }
  });
})();
