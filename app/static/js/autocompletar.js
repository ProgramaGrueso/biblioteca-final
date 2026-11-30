/* Autocompletado de socios.
 *
 * Uso: <input data-autocompletar data-destino="id_del_input_oculto"> guarda el id del socio
 * elegido en el campo oculto. Con data-ir, al elegir abre la ficha del socio.
 * Escribir «j» sugiere a los socios cuyo nombre (o apellido) empieza por J: José, Juan…
 *
 * Otras fuentes: data-fuente="/api/libros/sugerir" (o /api/usuarios/sugerir). Cada sugerencia trae
 * principal, detalle y, si existe, url: al elegir se abre esa página; si no, se rellena el campo y
 * se envía el formulario (data-enviar).
 */
(function () {
  document.querySelectorAll('input[data-autocompletar]').forEach(iniciar);

  function iniciar(input) {
    const destino = input.dataset.destino ? document.getElementById(input.dataset.destino) : null;
    const irAFicha = 'ir' in input.dataset;
    const fuente = input.dataset.fuente || '/api/socios/sugerir';
    const enviar = 'enviar' in input.dataset;
    const lista = document.createElement('ul');
    lista.className = 'sugerencias';
    lista.setAttribute('role', 'listbox');
    lista.hidden = true;
    input.parentNode.classList.add('con-sugerencias');
    input.parentNode.appendChild(lista);
    input.setAttribute('autocomplete', 'off');

    let items = [];
    let activo = -1;
    let temporizador = null;
    let ultima = 0;

    function exigirSeleccion() {
      if (!destino) return;
      const debeElegir = input.required || input.value.trim().length > 0;
      input.setCustomValidity(debeElegir && !destino.value ? 'Elige un socio de la lista.' : '');
    }

    function cerrar() { lista.hidden = true; activo = -1; }

    function marcar(i) {
      activo = i;
      Array.from(lista.children).forEach(function (li, k) {
        li.classList.toggle('activa', k === i);
        if (k === i) li.scrollIntoView({ block: 'nearest' });
      });
    }

    function elegir(i) {
      const s = items[i];
      if (!s) return;
      if (s.url) { window.location.href = s.url; return; }
      if (irAFicha) { window.location.href = '/socios/' + s.id; return; }
      if (enviar) { input.value = s.principal; cerrar(); input.form.submit(); return; }
      input.value = s.nombre + ' (' + s.codigo + ')';
      if (destino) destino.value = s.id;
      exigirSeleccion();
      cerrar();
    }

    function mostrar(datos) {
      items = datos;
      lista.innerHTML = '';
      if (!datos.length) {
        const vacio = document.createElement('li');
        vacio.className = 'vacia';
        vacio.textContent = 'Sin coincidencias';
        lista.appendChild(vacio);
      }
      datos.forEach(function (s, i) {
        const li = document.createElement('li');
        li.setAttribute('role', 'option');
        const n = document.createElement('strong');
        n.textContent = s.principal || s.nombre;
        const d = document.createElement('small');
        d.textContent = s.detalle || (s.codigo + ' · ' + s.carrera);
        li.append(n, d);
        li.addEventListener('mousedown', function (e) { e.preventDefault(); elegir(i); });
        lista.appendChild(li);
      });
      lista.hidden = false;
      activo = -1;
    }

    function buscar() {
      const q = input.value.trim();
      if (!q) { cerrar(); return; }
      const numero = ++ultima;
      fetch(fuente + '?q=' + encodeURIComponent(q), { credentials: 'same-origin' })
        .then(function (r) { return r.ok ? r.json() : []; })
        .then(function (datos) { if (numero === ultima) mostrar(datos); })
        .catch(cerrar);
    }

    input.addEventListener('input', function () {
      if (destino) destino.value = '';
      exigirSeleccion();
      clearTimeout(temporizador);
      temporizador = setTimeout(buscar, 120);
    });
    input.addEventListener('keydown', function (e) {
      if (lista.hidden) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); marcar(Math.min(activo + 1, items.length - 1)); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); marcar(Math.max(activo - 1, 0)); }
      else if (e.key === 'Enter' && activo >= 0) { e.preventDefault(); elegir(activo); }
      else if (e.key === 'Escape') { cerrar(); }
    });
    input.addEventListener('focus', function () { if (input.value.trim() && !destino?.value) buscar(); });
    input.addEventListener('blur', function () { setTimeout(cerrar, 120); });
    exigirSeleccion();
  }
})();
