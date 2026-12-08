// Progressive enhancement only: every page works without JavaScript.
(function () {
  document.documentElement.classList.add('js');

  // Live status on a document page: check every few seconds, announce changes, reload when done.
  var el = document.querySelector('[data-poll]');
  if (el) {
    var status = el.getAttribute('data-status');
    var live = document.getElementById('live-status');
    if (status === 'queued' || status === 'running') {
      var timer = setInterval(function () {
        fetch(el.getAttribute('data-poll'), { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (s) {
            if (s.status !== status) {
              status = s.status;
              if (live) live.textContent = 'Status: ' + s.label;
              if (status !== 'queued' && status !== 'running') {
                clearInterval(timer);
                setTimeout(function () { window.location.reload(); }, 1200);
              }
            }
          }).catch(function () {});
      }, 4000);
    }
  }

  // Character counters for alt text fields.
  document.querySelectorAll('textarea[data-maxlen]').forEach(function (t) {
    var max = parseInt(t.getAttribute('data-maxlen'), 10);
    var out = document.getElementById(t.id + '-count');
    if (!out) return;
    var update = function () {
      var n = t.value.replace(/\s+/g, ' ').trim().length;
      out.textContent = n + ' of ' + max + ' characters' + (n > max ? ' (too long: it will be shortened, and the full text moved to the description)' : '');
      out.classList.toggle('over', n > max);
    };
    t.addEventListener('input', update);
    update();
  });

  // Move focus to the error summary so screen reader users hear it first.
  var summary = document.getElementById('error-summary');
  if (summary) summary.focus();
})();
