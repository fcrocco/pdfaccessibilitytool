// Progressive enhancement only: every page works without JavaScript.
(function () {
  document.documentElement.classList.add('js');

  // Pages that show what is done ask for a new copy when the browser brings back a stored one (its Back
  // button), so a finished step never looks unfinished.
  if (document.querySelector('[data-fresh]')) {
    window.addEventListener('pageshow', function (e) { if (e.persisted) window.location.reload(); });
  }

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
            var detail = document.getElementById('job-detail');   // the place in line, on the processing page
            if (detail && (s.status === 'queued' || s.status === 'running') && detail.textContent !== s.detail) detail.textContent = s.detail;
            if (s.status !== status) {
              status = s.status;
              var badge = el.querySelector('.badge');
              if (badge) { badge.textContent = s.label; badge.className = 'badge badge-' + s.status; }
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

  // "Show password" boxes: switch the form's password fields between hidden and shown.
  document.querySelectorAll('[data-show-passwords]').forEach(function (box) {
    box.checked = false;
    box.addEventListener('change', function () {
      box.form.querySelectorAll('input[type=password], input[data-was-password]').forEach(function (f) {
        f.setAttribute('data-was-password', '1');
        f.type = box.checked ? 'text' : 'password';
      });
    });
  });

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

  // Upload page: drag and drop a PDF anywhere on the page into the file field. The native file input
  // still works on its own (keyboard, screen readers, no JavaScript); this only adds the drop target.
  var zone = document.querySelector('[data-dropzone]');
  if (zone) {
    var input = zone.querySelector('input[type=file]');
    var msg = zone.querySelector('.dropzone-status');
    var depth = 0;
    var isPdf = function (f) { return /\.pdf$/i.test(f.name) || f.type === 'application/pdf'; };
    var say = function (text, error) {
      msg.textContent = text; msg.classList.toggle('is-error', !!error);
      zone.classList.toggle('has-file', !error && !!(input.files && input.files.length));
    };
    var hasFiles = function (e) { return e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') !== -1; };
    document.addEventListener('dragenter', function (e) {
      if (!hasFiles(e)) return;
      depth++; zone.classList.add('is-dragover');
    });
    document.addEventListener('dragleave', function (e) {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) zone.classList.remove('is-dragover');
    });
    // Without preventDefault the browser would open the dropped PDF and leave this page.
    document.addEventListener('dragover', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault(); e.dataTransfer.dropEffect = 'copy';
    });
    document.addEventListener('drop', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0; zone.classList.remove('is-dragover');
      var files = e.dataTransfer.files;
      if (!files.length) return;
      var f = files[0];
      if (!isPdf(f)) { say('“' + f.name + '” is not a PDF. Please drop a PDF file.' + (input.files && input.files[0] ? ' “' + input.files[0].name + '” is still selected.' : ''), true); return; }
      try {
        var dt = new DataTransfer(); dt.items.add(f); input.files = dt.files;
      } catch (err) { say('Your browser could not take the dropped file. Please use the Choose file button.', true); return; }
      say('\u2713 Selected: ' + f.name + (files.length > 1 ? ' (only one file at a time; the others were left out)' : ''));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    });
    input.addEventListener('change', function () {
      var f = input.files && input.files[0];
      if (!f) { say(''); return; }
      if (!isPdf(f)) { say('“' + f.name + '” is not a PDF. Please choose a PDF file.', true); return; }
      if (!msg.classList.contains('is-error') && msg.textContent.indexOf(f.name) !== -1) return;
      say('\u2713 Selected: ' + f.name);
    });
    // Clicking anywhere in the box (not only on the button) opens the file picker.
    zone.addEventListener('click', function (e) { if (!e.target.closest('label, input')) input.click(); });
  }

  // Folder menu on the Upload page and a document's page: show the "New folder name" field only when "New folder…" is picked. A hidden
  // field is also disabled, so a name typed earlier can't override the folder picked from the menu.
  var folderMenu = document.querySelector('[data-folder-menu]');
  var newFolder = document.querySelector('[data-new-folder]');
  if (folderMenu && newFolder) {
    var nameInput = newFolder.querySelector('input');
    var sync = function () {
      var show = folderMenu.value === '__new__';
      newFolder.hidden = !show; nameInput.disabled = !show;
    };
    folderMenu.addEventListener('change', function () { sync(); });
    sync();
  }

  // Upload page: Enter never starts the upload (only the Upload button does). In "New folder name" it finishes the
  // name: the folder is picked in the menu, the box closes, and focus goes to the menu, which says the name. A
  // document's page does the same, and Save Folder saves it.
  var uploadForm = document.querySelector('[data-upload-form], [data-folder-form]');
  if (uploadForm) {
    uploadForm.addEventListener('keydown', function (e) {
      var el = e.target;
      if (e.key !== 'Enter' || e.isComposing || el.tagName !== 'INPUT' || el.type === 'file') return;
      e.preventDefault();
      if (!folderMenu || !newFolder || !newFolder.contains(el)) return;
      var name = el.value.trim().replace(/\s+/g, ' ');
      if (!name) return;
      var options = Array.prototype.slice.call(folderMenu.options);
      var pick = options.filter(function (o) {
        return o.value && o.value !== '__new__' && o.value.toLowerCase() === name.toLowerCase();
      })[0];
      if (!pick) {
        pick = folderMenu.querySelector('[data-added]') || document.createElement('option');
        pick.setAttribute('data-added', '');
        pick.value = name; pick.textContent = name;
        folderMenu.insertBefore(pick, options[options.length - 1]);
      }
      folderMenu.value = pick.value;
      sync();
      folderMenu.focus();
    });
  }

  // Review steps: Enter in a box does nothing, so the page doesn't jump while someone types. Only the buttons send it.
  // Without JavaScript, Enter saves what was typed and stays on the step (the hidden "keep" button).
  Array.prototype.forEach.call(document.querySelectorAll('button[name="action"][value="keep"]'), function (keep) {
    keep.form.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.isComposing && e.target.tagName === 'INPUT') e.preventDefault();
    });
  });

  // Move focus to the error summary so screen reader users hear it first.
  var summary = document.getElementById('error-summary');
  if (summary) summary.focus();

  // Review steps: Save Review stays gray until everything on the step is approved, and Approve and Approve All until
  // there is an answer to approve (alt text, a box's name, or a formula's LaTeX). Like the delete button, a gray
  // button stays focusable and says why when it's pressed. Without JavaScript, the server saves the page and says so.
  function gray(btn, why) {
    if (why) { btn.setAttribute('data-wait', why); btn.setAttribute('aria-disabled', 'true'); return; }
    btn.removeAttribute('data-wait'); btn.removeAttribute('aria-disabled');
    var note = btn.parentElement.querySelector('.wait-note');
    if (note && note.textContent) note.textContent = '';
  }
  document.querySelectorAll('button[data-wait]').forEach(function (btn) { gray(btn, btn.getAttribute('data-wait')); });
  document.addEventListener('click', function (e) {
    var btn = e.target.closest('button[data-wait]');
    if (!btn) return;
    e.preventDefault();
    btn.parentElement.querySelector('.wait-note').textContent = btn.getAttribute('data-wait');
  });
  var answers = Array.prototype.slice.call(document.querySelectorAll('[data-answer]'));
  if (answers.length) {
    var all = document.querySelector('button[data-elsewhere]');
    var answered = function (item) {
      return Array.prototype.some.call(item.querySelectorAll('[data-answer-box]'), function (box) {
        return box.type === 'checkbox' ? box.checked : box.value.trim();
      });
    };
    var syncAnswer = function (item) {
      var ok = answered(item), btn = item.querySelector('button[data-need]');
      if (btn) gray(btn, ok ? '' : btn.getAttribute('data-need'));
      item.toggleAttribute('data-unanswered', !ok);
    };
    var syncAll = function () {
      if (all) gray(all, +all.getAttribute('data-elsewhere') || document.querySelector('[data-unanswered]') ? all.getAttribute('data-need') : '');
    };
    answers.forEach(syncAnswer); syncAll();
    ['input', 'change'].forEach(function (kind) {
      document.addEventListener(kind, function (e) {
        var item = e.target.hasAttribute('data-answer-box') && e.target.closest('[data-answer]');
        if (item) { syncAnswer(item); syncAll(); }
      });
    });
    // "Use This Reading" fills in the box here; without JavaScript the server does
    document.addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-fill]');
      if (!btn) return;
      e.preventDefault();
      var box = document.getElementById(btn.getAttribute('data-fill'));
      box.value = btn.getAttribute('data-text');
      box.dispatchEvent(new Event('input', { bubbles: true }));
      box.focus();
    });
  }

  // Delete a document: the button looks unavailable (gray) until "Yes, delete this document" is ticked, then turns
  // blue. It stays focusable (aria-disabled, not disabled) so screen reader users can find it and hear why.
  // Pressing it early shows the same message the server would and moves focus to the box. Without JavaScript,
  // the server refuses a delete that isn't ticked.
  document.querySelectorAll('[data-confirm-delete]').forEach(function (form) {
    var box = form.querySelector('input[name="confirm"]');
    var btn = form.querySelector('button[type="submit"]');
    var note = form.querySelector('#delete-ready');
    if (!box || !btn) return;
    function sync() {
      var ready = box.checked;
      btn.setAttribute('aria-disabled', ready ? 'false' : 'true');
      if (note) note.textContent = ready ? '' : 'Tick "Yes, delete this document" first.';
      var err = form.querySelector('#confirm-error');
      if (ready && err) {  // ticking the box clears the earlier message
        err.remove();
        var field = box.closest('.field'); if (field) field.classList.remove('has-error');
        box.removeAttribute('aria-invalid'); box.removeAttribute('aria-describedby');
      }
    }
    box.addEventListener('change', sync);
    form.addEventListener('submit', function (e) {
      if (box.checked) return;
      e.preventDefault();
      var field = box.closest('.field');
      var err = form.querySelector('#confirm-error');
      if (!err && field) {
        err = document.createElement('p');
        err.className = 'field-error'; err.id = 'confirm-error';
        err.innerHTML = '<span class="visually-hidden">Error:</span> Tick the box to confirm that you want to delete this document.';
        field.insertBefore(err, field.firstChild);
        field.classList.add('has-error');
        box.setAttribute('aria-invalid', 'true'); box.setAttribute('aria-describedby', 'confirm-error');
      }
      box.focus();
    });
    sync();
  });
})();
