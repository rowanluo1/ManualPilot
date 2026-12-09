'use strict';
(() => {
  const paths = {
    workspace:'M4 4h16v16H4z M4 10h16 M10 10v10',
    library:'M4 5h5v15H4z M10 3h5v17h-5z M17 6l3-1 3 14-3 1z',
    play:'M5 4h14v16H5z M10 8l5 4-5 4z',
    settings:'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M12 3v2 M12 19v2 M3 12h2 M19 12h2 M5.6 5.6L7 7 M17 17l1.4 1.4 M5.6 18.4L7 17 M17 7l1.4-1.4',
    plus:'M12 5v14 M5 12h14', minus:'M5 12h14', search:'M10.5 3.5a7 7 0 1 0 0 14 7 7 0 0 0 0-14 M16 16l5 5',
    shield:'M12 3l8 3v6c0 5-8 9-8 9s-8-4-8-9V6z M8 12l3 3 5-6',
    panel:'M4 4h16v16H4z M9 4v16', file:'M5 3h9l5 5v13H5z M14 3v6h5 M8 13h8 M8 17h6',
    sliders:'M4 6h16 M4 12h16 M4 18h16 M8 3v6 M16 9v6 M10 15v6',
    'arrow-up':'M12 19V5 M6 11l6-6 6 6', 'arrow-right':'M5 12h14 M13 6l6 6-6 6',
    'chevron-left':'M15 5l-7 7 7 7', 'chevron-right':'M9 5l7 7-7 7',
    download:'M12 3v12 M7 10l5 5 5-5 M5 16v5h14v-5',
    external:'M14 3h7v7 M21 3l-11 11 M10 5H4v15h15v-6', close:'M6 6l12 12 M6 18L18 6',
    check:'M5 12l4 4L19 6', user:'M12 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M5 21v-2a7 7 0 0 1 14 0v2',
    message:'M4 4h16v13H9l-5 4z M8 9h8 M8 13h5', clock:'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18 M12 7v5l3 2',
    'file-search':'M13 3H5v18h14v-8 M13 3v6h6 M15 9a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M18 8l4 4',
    upload:'M12 16V3 M7 8l5-5 5 5 M4 16v5h16v-5', archive:'M4 4h16v5H4z M6 9v12h12V9 M10 13h4',
  };
  const icon = name => `<span data-icon="${name}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name] || paths.file}"/></svg></span>`;
  function hydrateIcons(root=document) {
    root.querySelectorAll('[data-icon]').forEach(el => { if (!el.firstElementChild) el.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[el.dataset.icon] || paths.file}"/></svg>`; });
  }
  const esc = value => String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));

window.MP_UI={icon,hydrateIcons,esc};
})();
