'use strict';
// Keep native select values/events for the application; render one consistent
// combobox with a keyboard-accessible listbox in both fnOS themes.
(function () {
  const controls = [];
  let opened = null;
  const chevron = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m6 8 4 4 4-4"/></svg>';
  const check = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m5 10 3 3 7-7"/></svg>';
  class Picker {
    constructor(select) {
      this.select = select;
      this.active = select.selectedIndex;
      this.wrapper = document.createElement('div');
      this.wrapper.className = 'picker';
      select.before(this.wrapper);
      this.wrapper.append(select);
      select.hidden = true;
      this.button = document.createElement('button');
      this.button.type = 'button';
      this.button.className = 'picker-trigger';
      this.button.id = select.id + '-trigger';
      this.button.setAttribute('role', 'combobox');
      this.button.setAttribute('aria-haspopup', 'listbox');
      this.button.setAttribute('aria-expanded', 'false');
      this.button.setAttribute('aria-label', select.getAttribute('aria-label') || select.labels?.[0]?.textContent || '选择');
      this.label = document.createElement('span');
      this.button.append(this.label);
      this.button.insertAdjacentHTML('beforeend', chevron);
      this.menu = document.createElement('div');
      this.menu.id = select.id + '-menu';
      this.menu.className = 'picker-menu';
      this.menu.setAttribute('role', 'listbox');
      this.menu.setAttribute('aria-label', this.button.getAttribute('aria-label'));
      this.menu.setAttribute('popover', 'manual');
      this.menu.hidden = true;
      this.button.setAttribute('aria-controls', this.menu.id);
      this.options=[];
      this.rebuildOptions();
      this.wrapper.append(this.button, this.menu);
      this.button.addEventListener('click', () => this.menu.hidden ? this.open() : this.close());
      this.button.addEventListener('keydown', event => this.keydown(event));
      select.addEventListener('change', () => this.sync());
      new MutationObserver(() => this.sync()).observe(select, {attributes:true,attributeFilter:['disabled'],childList:true,subtree:true,characterData:true});
      this.sync();
    }
    rebuildOptions() {
      if(opened===this)this.close();
      this.menu.replaceChildren();
      this.options = Array.from(this.select.options).map((option, index) => {
        const item = document.createElement('div');
        item.className = 'picker-option';
        item.id = this.select.id + '-option-' + index;
        item.setAttribute('role', 'option');
        const text = document.createElement('span');
        text.textContent = option.textContent;
        item.append(text);
        item.insertAdjacentHTML('beforeend', check);
        item.addEventListener('pointermove', () => this.highlight(index));
        item.addEventListener('pointerdown', event => event.preventDefault());
        item.addEventListener('click', () => this.choose(index));
        this.menu.append(item);
        return item;
      });
      this.optionSignature=JSON.stringify(Array.from(this.select.options,o=>[o.value,o.textContent,o.disabled]));
    }
    sync() {
      const signature=JSON.stringify(Array.from(this.select.options,o=>[o.value,o.textContent,o.disabled]));
      if(signature!==this.optionSignature)this.rebuildOptions();
      this.label.textContent = this.select.selectedOptions[0]?.textContent || '';
      this.button.disabled = this.select.disabled;
      this.options.forEach((option, index) => option.setAttribute('aria-selected', String(index === this.select.selectedIndex)));
      if (this.select.disabled) this.close();
    }
    highlight(index, scroll = false) {
      this.active = index;
      this.options.forEach((option, i) => option.classList.toggle('highlight', i === index));
      this.button.setAttribute('aria-activedescendant', this.options[index].id);
      if (scroll) this.options[index].scrollIntoView({block:'nearest'});
    }
    open() {
      if (this.select.disabled) return;
      if (opened && opened !== this) opened.close();
      opened = this;
      this.menu.hidden = false;
      if (typeof this.menu.showPopover === 'function') this.menu.showPopover();
      this.wrapper.classList.add('expanded');
      this.button.setAttribute('aria-expanded', 'true');
      const rect = this.button.getBoundingClientRect();
      this.menu.style.width = Math.min(innerWidth - 24, Math.max(rect.width, 200)) + 'px';
      this.menu.style.left = Math.max(12, Math.min(rect.left, innerWidth - this.menu.offsetWidth - 12)) + 'px';
      this.menu.style.top = Math.max(12, rect.bottom + 8 + this.menu.offsetHeight > innerHeight - 12 ? rect.top - this.menu.offsetHeight - 8 : rect.bottom + 8) + 'px';
      this.highlight(Math.max(0, this.select.selectedIndex), true);
    }
    close() {
      if (!this.menu.hidden && typeof this.menu.hidePopover === 'function') this.menu.hidePopover();
      this.menu.hidden = true;
      this.wrapper.classList.remove('expanded');
      this.button.setAttribute('aria-expanded', 'false');
      this.button.removeAttribute('aria-activedescendant');
      if (opened === this) opened = null;
    }
    choose(index) {
      const changed = this.select.selectedIndex !== index;
      this.select.selectedIndex = index;
      this.sync();
      this.close();
      this.button.focus({preventScroll:true});
      if (changed) this.select.dispatchEvent(new Event('change', {bubbles:true}));
    }
    keydown(event) {
      if (event.key === 'Escape' || event.key === 'Tab') {
        this.close();
        if (event.key === 'Escape') event.preventDefault();
        return;
      }
      if (['ArrowDown','ArrowUp','Home','End','Enter',' '].includes(event.key)) {
        event.preventDefault();
        if (this.menu.hidden) { this.open(); return; }
        if (event.key === 'Enter' || event.key === ' ') { this.choose(this.active); return; }
        const end = this.options.length - 1;
        const target = event.key === 'Home' ? 0 : event.key === 'End' ? end : Math.max(0,Math.min(end,this.active+(event.key==='ArrowDown'?1:-1)));
        this.highlight(target, true);
      }
    }
  }
  document.querySelectorAll('select').forEach(select => controls.push(new Picker(select)));
  document.addEventListener('pointerdown', event => { if(opened && !opened.wrapper.contains(event.target)) opened.close(); });
  document.addEventListener('scroll', event => { if(opened && !opened.menu.contains(event.target)) opened.close(); }, true);
  window.addEventListener('resize', () => opened?.close());
  document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('close', () => opened?.close()));
  window.ZoneSelect = {sync: () => controls.forEach(control => control.sync()), close: () => opened?.close()};
})();
