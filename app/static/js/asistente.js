/* Asistente conversacional: formulario + fetch al endpoint JSON. */
(function () {
  const form = document.getElementById('form-asistente');
  if (!form) return;
  const chat = document.getElementById('chat');
  const pregunta = document.getElementById('pregunta');
  const socio = document.getElementById('socio-ia');
  const boton = document.getElementById('enviar-ia');
  const csrf = form.querySelector('input[name="_csrf"]').value;

  function burbuja(texto, clase) {
    const div = document.createElement('div');
    div.className = 'mensaje ' + clase;
    const b = document.createElement('div');
    b.className = 'burbuja';
    const p = document.createElement('p');
    p.textContent = texto;
    b.appendChild(p);
    div.appendChild(b);
    chat.appendChild(div);
    chat.scrollTop = chat.scrollHeight;
    return b;
  }

  function tarjetas(libros) {
    if (!libros || !libros.length) return;
    const rejilla = document.createElement('div');
    rejilla.className = 'rejilla-libros compacta';
    libros.forEach(function (l) {
      const a = document.createElement('a');
      a.className = 'mini-libro';
      a.href = '/libro/' + (l.libro_id || l.id);
      const t = document.createElement('strong');
      t.textContent = l.titulo || 'Sin título';
      const au = document.createElement('small');
      au.textContent = l.autores || '';
      const motivo = document.createElement('small');
      motivo.className = 'motivo';
      motivo.textContent = l.motivo || '';
      a.appendChild(t);
      a.appendChild(au);
      if (l.motivo) a.appendChild(motivo);
      rejilla.appendChild(a);
    });
    chat.appendChild(rejilla);
    chat.scrollTop = chat.scrollHeight;
  }

  form.addEventListener('submit', async function (e) {
    e.preventDefault();
    const texto = pregunta.value.trim();
    if (!texto) return;
    burbuja(texto, 'mensaje-usuario');
    pregunta.value = '';
    const espera = burbuja('Buscando en el catálogo…', 'mensaje-bot');
    boton.disabled = true;
    try {
      const resp = await fetch('/api/asistente', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
        body: JSON.stringify({ pregunta: texto, socio_id: socio.value || null })
      });
      const datos = await resp.json();
      espera.closest('.mensaje').remove();
      const b = burbuja(datos.texto || datos.error || 'No se obtuvo respuesta.', 'mensaje-bot');
      if (datos.modelo) {
        const m = document.createElement('small');
        m.className = 'modelo';
        m.textContent = 'Modelo: ' + datos.modelo;
        b.appendChild(m);
      }
      tarjetas(datos.libros);
    } catch (err) {
      espera.closest('.mensaje').remove();
      burbuja('No se pudo conectar con el asistente. Intenta nuevamente.', 'mensaje-bot');
    } finally {
      boton.disabled = false;
      pregunta.focus();
    }
  });

  pregunta.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
})();
