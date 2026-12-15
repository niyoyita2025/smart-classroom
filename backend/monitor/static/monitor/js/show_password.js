(function () {
  function addToggle(input) {
    if (input.dataset.toggleReady) return;
    input.dataset.toggleReady = '1';
    var wrap = document.createElement('div');
    wrap.className = 'position-relative';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    input.classList.add('pe-5');
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-link position-absolute top-50 end-0 translate-middle-y text-muted p-2 border-0';
    btn.setAttribute('aria-label', 'Show password');
    btn.setAttribute('aria-pressed', 'false');
    btn.innerHTML = '<i class="bi bi-eye"></i>';
    btn.addEventListener('click', function () {
      var show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      btn.setAttribute('aria-pressed', String(show));
      btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
      btn.innerHTML = show ? '<i class="bi bi-eye-slash"></i>' : '<i class="bi bi-eye"></i>';
    });
    wrap.appendChild(btn);
  }
  document.querySelectorAll('input[type="password"]').forEach(addToggle);
})();
