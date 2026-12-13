(() => {
  function sync() {
    let mode;
    try { mode = parent.document.body.getAttribute('theme-mode'); } catch (_) {}
    document.documentElement.dataset.theme=mode || (matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
  }
  sync();
  try {new MutationObserver(sync).observe(parent.document.body,{attributes:true,attributeFilter:['theme-mode']});}catch(_){}
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change',sync);
})();
