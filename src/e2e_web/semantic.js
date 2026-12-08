((testIdAttribute, makeAccName) => {
  const key = Symbol.for('e2e.web.semantic.v1');
  if (globalThis[key]) {
    globalThis[key].setTestIdAttribute?.(testIdAttribute);
    return;
  }
  const roots = new WeakMap(), ids = new WeakMap(), elements = new Map(), search = new Map();
  const internals = new WeakMap();
  let sawClosedRoot = false;
  const ariaState = (el, attribute, property) =>
    (el.getAttribute('aria-' + attribute) ?? internals.get(el)?.[property])?.toLowerCase();
  let observedOwners = new WeakMap();
  const documentId = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
  let next = 0;
  const original = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function(init) {
    const root = original.call(this, init);
    if (root.mode === 'closed') { sawClosedRoot = true; roots.set(this, root); }
    return root;
  };
  const attachInternals = HTMLElement.prototype.attachInternals;
  if (attachInternals) {
    HTMLElement.prototype.attachInternals = function(...args) {
      const result = attachInternals.apply(this, args);
      internals.set(this, result);
      if (result.shadowRoot?.mode === 'closed') { sawClosedRoot = true; roots.set(this, result.shadowRoot); }
      return result;
    };
  }
  const clean = value => String(value ?? '').replace(/\s+/g, ' ').trim().slice(0, 512);
  const testIdOf = el => (el.getAttribute(testIdAttribute) ?? '').slice(0, 512);
  const passwordSelector = 'input[type=password i],[autocomplete~=current-password i],[autocomplete~=new-password i]';
  const secureSelector = passwordSelector + ',[autocomplete~=one-time-code i]';
  const secretFields = new WeakSet();
  const isSecureField = el => el.matches?.(secureSelector) || secretFields.has(el);
  const buttonInput = type => ['button', 'submit', 'reset', 'image'].includes(type);
  const skippedTags = 'script,style,noscript,template,head,meta,link,title,base,param,source,track,col,colgroup,frame,frameset,object,embed,next-route-announcer';
  const opaqueTags = 'svg,math,canvas,video,audio';
  const nonEditorTags = opaqueTags + ',iframe,img,hr,br,wbr,area,a,button,input,textarea,select';
  const inlineTextRoles = new Set(['text','code','emphasis','strong','mark','deletion','insertion','subscript','superscript']);
  const structure = {
    progress:'progressbar', meter:'meter', output:'status', article:'article', aside:'complementary', details:'group', dialog:'dialog',
    address:'group', optgroup:'group', fieldset:'group', main:'main', nav:'navigation',
    ol:'list', ul:'list', menu:'list', li:'listitem', figure:'figure', hr:'separator',
    p:'paragraph', blockquote:'blockquote', pre:'code', code:'code', em:'emphasis',
    strong:'strong', del:'deletion', ins:'insertion', sub:'subscript', sup:'superscript',
    mark:'mark', time:'time', s:'deletion',
    dl:'list', dt:'term', dd:'definition', search:'search', math:'math',
    table:'table', thead:'rowgroup', tbody:'rowgroup', tfoot:'rowgroup', tr:'row', td:'cell',
  };
  const parentOf = el => el.parentElement || el.getRootNode()?.host || null;
  const editingHostOf = el => el instanceof HTMLElement && el.isContentEditable &&
    !el.matches(nonEditorTags) && !el.parentElement?.isContentEditable;
  const renderedChildren = el => {
    const assigned = el.tagName === 'SLOT' ? el.assignedNodes() : [];
    return assigned.length ? assigned : (el.shadowRoot || roots.get(el) || el).childNodes;
  };
  const flatParentOf = el => {
    if (el.assignedSlot) return el.assignedSlot;
    const root = roots.get(el.parentElement);
    if (root) {
      for (const slot of root.querySelectorAll('slot')) {
        if (slot.assignedElements().includes(el)) return slot;
      }
    }
    return parentOf(el);
  };
  const inside = (el, ancestor, parent = flatParentOf) => {
    for (let node = el; node; node = parent(node)) if (node === ancestor) return true;
    return false;
  };
  const scrollable = (el, style = getComputedStyle(el)) => {
    let axes = '';
    if (/^(auto|scroll|overlay)$/.test(style.overflowX) && el.scrollWidth > el.clientWidth) axes += 'x';
    if (/^(auto|scroll|overlay)$/.test(style.overflowY) && el.scrollHeight > el.clientHeight) axes += 'y';
    return axes;
  };
  const concreteRoles = new Set([
    'alert', 'alertdialog', 'application', 'article', 'banner', 'blockquote', 'button', 'caption',
    'cell', 'checkbox', 'code', 'columnheader', 'combobox', 'complementary', 'contentinfo', 'definition',
    'deletion', 'dialog', 'directory', 'document', 'emphasis', 'feed', 'figure', 'form',
    'generic', 'grid', 'gridcell', 'group', 'heading', 'img', 'insertion', 'link',
    'list', 'listbox', 'listitem', 'log', 'main', 'mark', 'marquee', 'math',
    'meter', 'menu', 'menubar', 'menuitem', 'menuitemcheckbox', 'menuitemradio', 'navigation', 'none',
    'note', 'option', 'paragraph', 'presentation', 'progressbar', 'radio', 'radiogroup', 'region',
    'row', 'rowgroup', 'rowheader', 'scrollbar', 'search', 'searchbox', 'separator', 'slider',
    'spinbutton', 'status', 'strong', 'subscript', 'superscript', 'switch', 'tab', 'table',
    'tablist', 'tabpanel', 'term', 'textbox', 'time', 'timer', 'toolbar', 'tooltip',
    'tree', 'treegrid', 'treeitem',
  ]);
  const roleToken = text => text?.split(/[\t\n\f\r ]+/).find(token => concreteRoles.has(token));
  const explicitRole = el => roleToken(el.getAttribute('role'));
  const globalAria = ['atomic','busy','controls','current','describedby','details','dropeffect','flowto','grabbed',
    'hidden','keyshortcuts','live','owns','relevant'];
  const genericTags = new Set(['div','span']);
  const namingProhibited = new Set(['caption','code','del','em','ins','p','strong','sub','sup']);
  const hasGlobalAria = el => {
    const tag = el.tagName.toLowerCase();
    return globalAria.some(attr => el.hasAttribute('aria-' + attr)) ||
      (!genericTags.has(tag) && el.hasAttribute('aria-roledescription')) ||
      (!namingProhibited.has(tag) && el.matches('[aria-label],[aria-labelledby]'));
  };
  const focusable = el => !el.matches(':disabled') && (
    el.matches('button,details,select,textarea,input:not([type=hidden i]),a[href],area[href]') ||
    editingHostOf(el) || !Number.isNaN(Number(String(el.getAttribute('tabindex')))));
  const paintedBox = el => {
    if (el.children.length || el.shadowRoot || roots.has(el) || el.hasAttribute('role') || clean(el.textContent)) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 12 || rect.height < 12) return false;
    const style = getComputedStyle(el);
    return style.backgroundImage !== 'none' ||
      !['transparent', 'rgba(0, 0, 0, 0)'].includes(style.backgroundColor) && !/, 0\)$/.test(style.backgroundColor) ||
      parseFloat(style.outlineWidth) > 0 && style.outlineStyle !== 'none' ||
      ['Top','Right','Bottom','Left'].some(side => parseFloat(style[`border${side}Width`]) > 0 &&
        !['none','hidden'].includes(style[`border${side}Style`]));
  };
  const role = (el, axes) => {
    let explicit = explicitRole(el) || roleToken(internals.get(el)?.role);
    if ((explicit === 'none' || explicit === 'presentation') && (focusable(el) || hasGlobalAria(el))) {
      explicit = undefined;
    }
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (!explicit) {
      if (tag === 'iframe') return 'iframe';
      if (editingHostOf(el)) return 'textbox';
      if (tag === 'svg') return 'img';
      if (tag === 'header' || tag === 'footer') {
        let scoped = false;
        for (let p = flatParentOf(el); p && !scoped; p = flatParentOf(p)) {
          scoped = p.matches('article,aside,main,nav,section') ||
            ['article','complementary','main','navigation','region'].includes(explicitRole(p));
        }
        if (!scoped) return tag === 'header' ? 'banner' : 'contentinfo';
      }
      if (tag === 'th') {
        // HTML-AAM: the scope attribute decides; without it, a header whose
        // neighbour is data is the row's, and a header-only row is a column's.
        const scope = (el.getAttribute('scope') || '').toLowerCase();
        if (scope === 'row' || scope === 'rowgroup') return 'rowheader';
        if (scope === 'col' || scope === 'colgroup') return 'columnheader';
        const previous = el.previousElementSibling, next = el.nextElementSibling;
        if (!previous && !next) {
          const row = el.parentElement;
          const table = row && row.tagName === 'TR' ? row.closest('table') : null;
          if (!table || table.rows.length > 1) return 'columnheader';
          return axes || el.hasAttribute(testIdAttribute) ? 'generic' : directTextOf(el) ? 'text' : '';
        }
        if (previous?.tagName === 'TH' && next?.tagName === 'TH') return 'columnheader';
        const hasDataNeighbor = [previous, next].some(cell => cell?.tagName === 'TD' &&
          (clean(cell.textContent) !== '' || cell.children.length > 0));
        return hasDataNeighbor ? 'rowheader' : 'columnheader';
      }
      if (tag === 'td') {
        const table = el.closest('table');
        return table && ['grid', 'treegrid'].includes(explicitRole(table)) ? 'gridcell' : 'cell';
      }
      const named = ['aria-label', 'aria-labelledby', 'title'].some(attr => clean(el.getAttribute(attr)));
      if (tag === 'section' && named) return 'region';
      if (tag === 'form' && named) return 'form';
      if (structure[tag]) return structure[tag];
    }
    if (!explicit && /^h[1-6]$/.test(tag)) return 'heading';
    if (!explicit && tag === 'input') {
      if (buttonInput(el.type) || el.type === 'file') return 'button';
      if (el.list && ['text', 'search', 'email', 'tel', 'url'].includes(el.type)) return 'combobox';
      if (el.type === 'hidden') return '';
      return ({checkbox:'checkbox',radio:'radio',range:'slider',number:'spinbutton',search:'searchbox'})[el.type] || 'textbox';
    }
    if (!explicit && tag === 'select') return el.multiple || el.size > 1 ? 'listbox' : 'combobox';
    const native = ({button:'button',a:el.hasAttribute('href')?'link':'',area:el.hasAttribute('href')?'link':'',textarea:'textbox',
      option:'option',img:'img',summary:'button',canvas:'canvas',iframe:'iframe'})[tag];
    if (native && !explicit) {
      // An unnamed decorative image is presentation: listing it would spend a
      // node on something no person reads or aims at.
      if (tag === 'img' && el.getAttribute('alt') === '' && !el.getAttribute('title') &&
          !hasGlobalAria(el) && !focusable(el)) return 'presentation';
      return native;
    }
    if (axes || el.hasAttribute('popover') || el.hasAttribute(testIdAttribute) || el.hasAttribute('aria-label') || hasOwnership(el) || clean(el.getAttribute('title')) ||
        el.hasAttribute('aria-labelledby') || internals.get(el)?.ariaLabel || el.hasAttribute('tabindex') ||
        el.hasAttribute('onclick') || typeof el.onclick === 'function' || tag === 'a') return 'generic';
    if (!el.children.length && clean(el.textContent)) return 'text';
    // A container whose own text reads inline with its children is a line of text,
    // not a control: its name would otherwise be an entire subtree.
    if (directTextOf(el) !== '') return 'text';
    return paintedBox(el) ? 'box' : '';
  };
  const referenceIds = value => [...new Set((value || '').trim().split(/\s+/).filter(Boolean))];
  const ownershipTargets = (el, limit = 512) => {
    const references = el.getAttribute('aria-owns');
    const reflected = el.ariaOwnsElements ?? (references === null ? internals.get(el)?.ariaOwnsElements : null);
    if (reflected) return {nodes:reflected.slice(0, limit), truncated:reflected.length > limit};
    const ids = referenceIds(references?.slice(0, 16384));
    const root = el.getRootNode();
    return {nodes:ids.slice(0, limit).map(id => root.getElementById?.(id)),
      truncated:ids.length > limit || (references?.length ?? 0) > 16384};
  };
  const hasOwnership = el => el.hasAttribute('aria-owns') ||
    !!(el.ariaOwnsElements?.length || internals.get(el)?.ariaOwnsElements?.length);
  const ownedElements = el => [...new Set(ownershipTargets(el).nodes)]
    .filter(node => node && node.ownerDocument === el.ownerDocument && !inside(node, el) && !inside(el, node));
  const popoverOf = el => {
    const target = el.matches('button,input[type=button i]') ? el.popoverTargetElement : null;
    return target?.popover != null ? target : null;
  };
  const projectControls = (nodes, lookup) => {
    const listed = new Set(nodes.map(node => node.id));
    for (const node of nodes) {
      const el = lookup.get(node.id).deref();
      const attr = el.getAttribute('aria-controls');
      const targets = el.ariaControlsElements ?? (attr === null ? internals.get(el)?.ariaControlsElements : null)
        ?? referenceIds(attr?.slice(0, 4096)).slice(0, 32).map(id => el.getRootNode().getElementById?.(id));
      const native = popoverOf(el);
      const related = native ? [native, ...targets] : targets;
      const controlled = [...new Set(related.slice(0, 32).map(target => ids.get(target)))]
        .filter(id => id !== node.id && listed.has(id));
      if (controlled.length) node.controls = controlled;
    }
  };
  const closedDetails = el => el.tagName === 'DETAILS' && !el.open;
  const firstSummary = el => el.querySelector(':scope > summary');
  const skipsContent = style => style.contentVisibility === 'hidden';
  const nameHides = (el, style) => el.getAttribute('aria-hidden')?.toLowerCase() === 'true' ||
    style.display === 'none';
  const {nameOf:accessibleName, descriptionOf, labelsOf, placeholderOf, renderedText} = makeAccName({
    roleOf:el => role(el, ''), childrenOf:renderedChildren,
    ownedBy:el => ownedElements(el).filter(node => inActiveModal(node)), hiddenByAncestor:el => hiddenAncestor(el),
    styleHides:nameHides, internalsOf:el => internals.get(el),
    secure:isSecureField, skip:el => el.matches(skippedTags),
    editingHost:editingHostOf, closedDetails, firstSummary,
  });
  const LINE_BREAKING = new Set(['iframe','img','input','select','textarea','br','video','canvas','audio','svg','math','object','embed']);
  const directTextOf = el => {
    if (skipsContent(getComputedStyle(el))) return '';
    let text = '';
    for (const node of el.childNodes) if (node.nodeType === 3) text += node.textContent;
    return text.replace(/\s+/g, ' ').trim();
  };
  const flowsInLine = (el, style = getComputedStyle(el)) => !el.matches(skippedTags) && !editingHostOf(el) &&
    !LINE_BREAKING.has(el.tagName.toLowerCase()) && !hidesSubtree(el, style) && !skipsContent(style) &&
    style.visibility === 'visible' && (/^(inline|ruby)/.test(style.display) || style.display === 'contents') &&
    (style.display === 'contents' || el.tagName === 'SLOT' || boxHasArea(el) ||
      style.overflowX === 'visible' || style.overflowY === 'visible');
  const lineRunOf = (el, depth = 0) => {
    if (depth > 8 || skipsContent(getComputedStyle(el))) return '';
    let text = '';
    for (const node of renderedChildren(el)) {
      if (text.length > 2048) break;
      if (node.nodeType === 3) { text += node.textContent; continue; }
      if (node.nodeType !== 1 || node.matches(skippedTags)) continue;
      const style = getComputedStyle(node);
      if (hidesSubtree(node, style)) continue;
      if (isSecureField(node)) { text += ' '; continue; }
      if (flowsInLine(node, style)) text += lineRunOf(node, depth + 1);
      else if (LINE_BREAKING.has(node.tagName.toLowerCase()) || boxHasArea(node)) text += ' ';
    }
    return text;
  };
  const offersAction = el => el.tagName === 'A' || el.hasAttribute('onclick') ||
    typeof el.onclick === 'function' || /^\s*[+-]?\d/.test(el.getAttribute('tabindex') || '');
  const readInParentLine = el => {
    let depth = 0;
    for (let node = el, parent = flatParentOf(node); parent; node = parent, parent = flatParentOf(node)) {
      if (++depth > 8 || !flowsInLine(node)) return false;
      if (directTextOf(parent) !== '') {
        return getComputedStyle(parent).visibility === 'visible' &&
          lineRunOf(parent).replace(/\s+/g, ' ').trim().length <= 512;
      }
    }
    return false;
  };
  const ownsLine = el => directTextOf(el) !== '' || (offersAction(el) && readInParentLine(el));
  // Text that reads inline with the element's other content, as a sentence does.
  const lineTextOf = el => {
    if (el.matches('input, textarea, select, iframe, img, svg, canvas, video, audio')) return '';
    if (isSecureField(el)) return '';
    if (!ownsLine(el)) return '';
    return clean(lineRunOf(el));
  };
  const offeredOption = option => {
    for (let p = option; p && p.tagName !== 'SELECT'; p = p.parentElement) {
      const style = getComputedStyle(p);
      if (hidesSubtree(p, style) || skipsContent(style)) return false;
    }
    return true;
  };
  const selectOptions = el => {
    const limit = 60;
    const options = new Set();
    const scanLimit = 512;
    for (const option of Array.prototype.slice.call(el.selectedOptions, 0, limit)) {
      if (offeredOption(option)) options.add(option);
    }
    let examined = 0, truncated = el.selectedOptions.length > limit;
    while (examined < Math.min(el.options.length, scanLimit)) {
      const option = el.options[examined++];
      if (!offeredOption(option) || options.has(option)) continue;
      if (options.size === limit) { truncated = true; break; }
      options.add(option);
    }
    return {choices:[...options].sort((a, b) => a.index - b.index),
      truncated:truncated || examined < el.options.length};
  };
  const summarizeOptions = (el, {choices, truncated}) => ({
    options: choices.map(option => ({
      name: clean(option.label), index: option.index,
      ...(option.parentElement?.tagName === 'OPTGROUP' ? {group: clean(option.parentElement.label)} : {}),
      selected: option.selected, disabled: option.matches(':disabled'),
    })), multiple: el.multiple, options_truncated: truncated,
  });
  const focusedElement = () => {
    let active = document.activeElement;
    while (active) {
      const inner = (active.shadowRoot || roots.get(active))?.activeElement;
      if (!inner) break;
      active = inner;
    }
    return active;
  };
  const modalOrder = new WeakMap(), modalRefs = new WeakMap(), trackedModals = new Set();
  let opening = 0;
  const isModal = el => {
    try { return el.matches('dialog:modal'); } catch { return false; }
  };
  if (typeof HTMLDialogElement !== 'undefined' && typeof HTMLDialogElement.prototype.showModal === 'function') {
    const showModal = HTMLDialogElement.prototype.showModal;
    const listen = EventTarget.prototype.addEventListener;
    const watched = new WeakSet();
    const recordModal = dialog => {
      if (!modalRefs.has(dialog)) modalRefs.set(dialog, new WeakRef(dialog));
      modalOrder.set(dialog, ++opening);
      trackedModals.add(modalRefs.get(dialog));
    };
    HTMLDialogElement.prototype.showModal = function(...args) {
      const dialog = this;
      if (!watched.has(dialog)) {
        watched.add(dialog);
        listen.call(dialog, 'beforetoggle', event => {
          if (event.newState === 'open') recordModal(dialog);
        });
      }
      const opens = !dialog.open;
      const before = modalOrder.get(dialog);
      const result = showModal.apply(dialog, args);
      if (opens && isModal(dialog) && modalOrder.get(dialog) === before) recordModal(dialog);
      return result;
    };
  }
  const collectModals = (root, found) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.localName === 'dialog' && isModal(el)) found.add(el);
      const shadow = el.shadowRoot || roots.get(el);
      if (shadow) collectModals(shadow, found);
    }
    return found;
  };
  let scanModal;
  const findActiveModal = () => {
    for (let node = focusedElement(); node; node = flatParentOf(node)) {
      if (isModal(node)) return node;
    }
    const open = new Set();
    for (const ref of trackedModals) {
      const el = ref.deref();
      if (el && isModal(el)) open.add(el);
      else trackedModals.delete(ref);
    }
    collectModals(document, open);
    if (open.size < 2) return open.values().next().value || null;
    let newest = null, order = 0;
    for (const el of open) {
      const current = modalOrder.get(el);
      if (current === undefined) return null;
      if (current > order) { newest = el; order = current; }
    }
    return newest;
  };
  const selectionOf = el => {
    if (isSecureField(el)) return '';
    if (typeof el.selectionStart === 'number') return clean(el.value.slice(el.selectionStart, el.selectionEnd));
    if (!el.isContentEditable) return '';
    const root = el.getRootNode();
    const selected = root.getSelection?.() || document.getSelection();
    return selected?.anchorNode && selected?.focusNode && el.contains(selected.anchorNode) && el.contains(selected.focusNode)
      ? clean(selected.toString()) : '';
  };
  const originAndPath = raw => {
    try {
      const url = new URL(raw, document.baseURI);
      if (url.protocol === 'http:' || url.protocol === 'https:') {
        const suffix = (url.search ? '?\u2026' : '') + (url.hash ? '#\u2026' : '');
        return clean(url.origin + url.pathname + suffix);
      }
      if (url.protocol === 'mailto:' || url.protocol === 'tel:') {
        return clean(url.protocol + url.pathname + (url.search ? '?\u2026' : ''));
      }
      if (url.protocol === 'blob:') {
        const inner = originAndPath(url.pathname);
        return inner ? `blob:${inner}` : 'blob:\u2026';
      }
      if (url.protocol === 'data:' || url.protocol === 'javascript:') return `${url.protocol}\u2026`;
      return clean(url.protocol + (url.origin && url.origin !== 'null' ? url.origin.slice(url.protocol.length) : '') + url.pathname);
    } catch { return ''; }
  };
  const linkDestination = el => {
    if (!el.matches('a[href],area[href]')) return '';
    return originAndPath(el.getAttribute('href'));
  };
  const httpLinkHref = el => {
    if (!el.matches('a[href],area[href]')) return '';
    try {
      const url = new URL(el.getAttribute('href'), document.baseURI);
      return url.protocol === 'http:' || url.protocol === 'https:' ? clean(url.origin + url.pathname) : '';
    } catch { return ''; }
  };
  const disabledRoles = new Set(['application','button','checkbox','columnheader','combobox','grid',
    'gridcell','group','link','listbox','menu','menubar','menuitem','menuitemcheckbox','menuitemradio',
    'option','radio','radiogroup','row','rowheader','scrollbar','searchbox','separator','slider','spinbutton',
    'switch','tab','tablist','textbox','toolbar','tree','treegrid','treeitem']);
  const disabledOf = (el, role) => {
    if (el.matches(':disabled')) return true;
    for (let p = el; p; p = flatParentOf(p)) {
      const attr = ariaState(p, 'disabled', 'ariaDisabled');
      if (attr === 'true' || attr === 'false') return attr === 'true' && (p === el || disabledRoles.has(role));
    }
    return false;
  };
  const readOnlyOf = el => el.readOnly === true || ariaState(el, 'readonly', 'ariaReadOnly') === 'true';
  const focusedInput = el => {
    if (!el.isConnected || hiddenAncestor(el) || disabledOf(el, role(el, '')) || readOnlyOf(el)) return null;
    if (el instanceof HTMLInputElement) {
      return !['button','checkbox','color','file','hidden','image','radio','range','reset','submit'].includes(el.type)
        ? 'editable' : null;
    }
    if (el instanceof HTMLTextAreaElement) return 'editable';
    if (el.isContentEditable && !el.matches(nonEditorTags)) {
      for (let host = el; host?.isContentEditable; host = host.parentElement) {
        if (readOnlyOf(host) || disabledOf(host, 'textbox')) return null;
      }
      return 'editable';
    }
    return (focusable(el) || el.matches(':focus')) && !el.matches('html,body,a,button,select,iframe,frame') ? 'keyboard' : null;
  };
  const rangeRoles = new Set(['slider','spinbutton','progressbar','meter','scrollbar']);
  const checkableRoles = new Set(['checkbox','radio','switch','menuitemcheckbox','menuitemradio','option','treeitem']);
  const checkState = el => {
    const control = el.matches('input') ? el : el.closest('label')?.control || el;
    const native = control.matches('input[type=checkbox],input[type=radio]');
    const controlRole = role(control, '');
    const checked = ariaState(control, 'checked', 'ariaChecked');
    const checkable = native || (checkableRoles.has(controlRole) && (checked !== undefined ||
      (controlRole !== 'option' && controlRole !== 'treeitem')));
    return {
      connected: control.isConnected,
      type: native ? control.type : null,
      role: controlRole,
      checkable,
      disabled: disabledOf(control, controlRole),
      checked: native ? control.checked : checked === 'true',
      mixed: native ? control.indeterminate : checked === 'mixed',
    };
  };
  const describe = (el, axes = scrollable(el), r = role(el, axes)) => {
    const rect = el.getBoundingClientRect();
    const nativeCheck = el.matches('input[type=checkbox],input[type=radio]');
    const ariaChecked = ariaState(el, 'checked', 'ariaChecked');
    const disabled = disabledOf(el, r);
    const readonly = readOnlyOf(el);
    const editingHost = editingHostOf(el);
    const editable = editingHost || el.matches('textarea') ||
      (el.matches('input') && !['button','submit','reset','image','checkbox','radio','file','range','hidden'].includes(el.type));
    const expanded = ariaState(el, 'expanded', 'ariaExpanded');
    const popover = popoverOf(el);
    const pressed = ariaState(el, 'pressed', 'ariaPressed');
    const details = el.tagName === 'DETAILS'
      ? el
      : (el.tagName === 'SUMMARY' && el.parentElement?.tagName === 'DETAILS' ? el.parentElement : null);
    const activeId = el.getAttribute('aria-activedescendant');
    const active = el.ariaActiveDescendantElement ?? (activeId === null
      ? internals.get(el)?.ariaActiveDescendantElement
      : el.getRootNode().getElementById?.(activeId));
    const focused = el.getRootNode().activeElement === el && !(el.shadowRoot || roots.get(el))?.activeElement;
    const selection = focused ? selectionOf(el) : '';
    const masked = isSecureField(el);
    let rawValue = !masked && !nativeCheck && el.matches('input,textarea,select,progress,meter') ? el.value : '';
    let valueText = '';
    if (rangeRoles.has(r) && !masked) {
      const nativeValue = el.tagName === 'PROGRESS' && !el.hasAttribute('value') ? '' : rawValue;
      const elementInternals = internals.get(el);
      rawValue = el.getAttribute('aria-valuenow') ?? elementInternals?.ariaValueNow ?? nativeValue;
      valueText = clean(el.getAttribute('aria-valuetext') ?? elementInternals?.ariaValueText);
    }
    if (!masked && editingHost) {
      const rendered = el.innerText.replace(/\uFEFF/g, '');
      const text = el.textContent.replace(/\uFEFF/g, '');
      rawValue = text === '' || (rendered === '\n' && !text.trim()) ? '' : rendered;
    }
    const value = masked ? '<masked>' : (editingHost ? rawValue.slice(0, 512) : clean(rawValue));
    const href = r === 'link' ? httpLinkHref(el) : '';
    const nodeName = accessibleName(el, r);
    const placeholder = placeholderOf(el, r);
    const level = Number(el.getAttribute('aria-level'));
    const headingLevel = Number.isSafeInteger(level) && level > 0 ? level :
      (/^H[1-6]$/.test(el.tagName) ? Number(el.tagName[1]) : 2);
    const purpose = el.matches(passwordSelector) ? 'password'
      : el.matches('[autocomplete~=one-time-code i]') ? 'one-time-code'
      : el.matches('[autocomplete~=username i]') ? 'username' : '';
    const attributes = {};
    for (const attribute of el.attributes) {
      if (!attribute.name.startsWith('aria-') &&
          !['type', 'autocomplete', 'required', 'placeholder', 'min', 'max', 'step', 'role', 'href'].includes(attribute.name)) continue;
      if (masked && attribute.name === 'value') continue;
      if (attribute.name === 'href') {
        const safeHref = linkDestination(el);
        if (safeHref) attributes.href = safeHref;
        continue;
      }
      attributes[attribute.name] = clean(attribute.value);
    }
    const namedNotification = ['alert', 'status'].includes(r) &&
      (el.hasAttribute('aria-label') || el.hasAttribute('aria-labelledby') || el.labels?.length);
    const description = descriptionOf(el, nodeName);
    const message = namedNotification ? renderedText(el) : '';
    const lineText = lineTextOf(el);
    return {role:r,name:nodeName,
      ...(placeholder ? {placeholder} : {}),
      ...(description && description !== nodeName ? {description} : {}),
      ...(r === 'heading' ? {level:headingLevel} : {}),
      ...(message && message !== nodeName ? {message} : {}),
      test_id:testIdOf(el),
      text:lineText && lineText !== nodeName ? lineText : '',
      ...(href ? {href} : {}),
      disabled, readonly, editable:editable && !readonly && !disabled,
      checked:nativeCheck ? el.checked : ariaChecked === 'true',
      indeterminate:nativeCheck ? el.indeterminate : ariaChecked === 'mixed',
      selected:el.tagName === 'OPTION' ? el.selected : ariaState(el, 'selected', 'ariaSelected') === 'true',
      expanded:expanded === undefined ? (popover ? popover.matches(':popover-open') : details?.open ?? null) : expanded === 'true',
      pressed:pressed === 'mixed' ? 'mixed' : (pressed === undefined ? null : pressed === 'true'),
      focused,
      secure:masked,
      ...(purpose ? {purpose} : {}),
      ...(Object.keys(attributes).length ? {attributes} : {}),
      ...(selection ? {selection} : {}),
      ...(active?.isConnected ? {active_descendant: accessibleName(active, role(active, ''))} : {}),
      ...(ariaState(el, 'multiselectable', 'ariaMultiSelectable') === 'true' ? {multiselectable:true} : {}),
      scrollable:axes,
      input_type:typeof el.type === 'string' ? el.type : '',
      value,
      ...(valueText ? {value_text:valueText} : {}),
      ...(editable && !masked && typeof rawValue === 'string' && value === rawValue && (editingHost || rawValue === el.value) ? {value_exact:true} : {}),
      bounds:{x:rect.x,y:rect.y,width:rect.width,height:rect.height},
      in_viewport:rect.bottom>0 && rect.right>0 && rect.top<innerHeight && rect.left<innerWidth};
  };
  // Rely on computed display rather than the hidden attribute so CSS-overridden
  // [hidden] and hidden="until-found" stay observable like Chromium's AXTree.
  const hidesSubtree = (el, style) => el.getAttribute('aria-hidden')?.toLowerCase() === 'true' ||
    style.display === 'none' || el.hasAttribute('inert') || style.getPropertyValue('interactivity') === 'inert';
  const renderHiddenAncestor = el => {
    for (let p=el, child=null; p; child=p, p=flatParentOf(p)) {
      const style = getComputedStyle(p);
      if (style.display === 'none' || (child && (skipsContent(style) ||
          (closedDetails(p) && child !== firstSummary(p))))) return true;
    }
    return false;
  };
  const hiddenAncestor = el => {
    for (let p=el, child=null; p; child=p, p=flatParentOf(p)) {
      const style = getComputedStyle(p);
      if (hidesSubtree(p, style) || (child && (skipsContent(style) ||
          (closedDetails(p) && child !== firstSummary(p))))) return true;
    }
    return false;
  };
  const activeModal = () => scanModal === undefined ? findActiveModal() : scanModal;
  const inActiveModal = el => {
    const modal = activeModal();
    return !modal || inside(el, modal);
  };
  const elementAt = ({x, y}) => {
    let el = document.elementFromPoint(x, y);
    while (el) {
      const inner = (el.shadowRoot || roots.get(el))?.elementFromPoint(x, y);
      if (!inner || inner === el || !inside(inner, el)) break;
      el = inner;
    }
    return el && inActiveModal(el) ? el : null;
  };
  const pointRoles = new Set(['button','link','checkbox','radio','switch','tab','treeitem','menuitem',
    'menuitemcheckbox','menuitemradio','option','textbox','searchbox','combobox','listbox','slider','spinbutton']);
  const pointOwner = hit => {
    for (let el = hit; el; el = flatParentOf(el)) {
      if (el.matches('canvas,video,audio')) return null;
      const kind = role(el, '');
      if (pointRoles.has(kind) || (kind === 'generic' && (testIdOf(el) || el.draggable))) return el;
    }
    return null;
  };
  const boxHasArea = el => {
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const textLaysOut = node => {
    const range = node.ownerDocument.createRange();
    range.selectNode(node);
    const rect = range.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  // A display:contents element has no box of its own; it is shown when some
  // child or text it carries is drawn.
  const contentsShow = (el, renderOnly = false) => {
    const visibility = getComputedStyle(el).visibility;
    for (const child of renderedChildren(el)) {
      if (child.nodeType === 1 && (renderOnly ? renderedVisible(child, false) : visible(child, false))) return true;
      if (child.nodeType === 3 && visibility === 'visible' && textLaysOut(child)) return true;
    }
    return false;
  };
  // A checkbox or radio hidden only by having no box, under a shown label of
  // its own that draws it. Chrome keeps it in the tree, and the label is what
  // a click reaches.
  const INTERACTIVE = 'a,button,input,select,textarea,summary,[contenteditable],[role="button"],[role="link"]';
  const centerOf = rect => [rect.x + rect.width / 2, rect.y + rect.height / 2];
  const ownHit = (el, labels, x, y) => el.getRootNode().elementsFromPoint(x, y)
    .find(hit => hit === el || labels.some(label => label.contains(hit)));
  const interactiveHit = (label, hit) => label.contains(hit?.closest(INTERACTIVE) ?? null);
  const drawnLabels = el => Array.from(el.labels || []).filter(label => {
    const style = getComputedStyle(label);
    return style.display !== 'contents' && style.visibility === 'visible' && boxHasArea(label) && !hiddenAncestor(label);
  });
  const labelShows = (el, style) => {
    if (!el.matches('input[type=checkbox],input[type=radio]')) return false;
    if (style.visibility !== 'visible' || skipsContent(style)) return false;
    const labels = drawnLabels(el);
    return labels.some(label => {
      const [x, y] = centerOf(label.getBoundingClientRect());
      return !interactiveHit(label, ownHit(el, labels, x, y));
    });
  };
  const clickStandIn = input => {
    if (!input.matches('input[type=checkbox],input[type=radio]') || disabledOf(input, role(input, ''))) return null;
    const labels = drawnLabels(input);
    input.scrollIntoView({block:'nearest', inline:'nearest'});
    const box = input.getBoundingClientRect();
    if (!box.width || !box.height) {
      for (const label of labels) {
        label.scrollIntoView({block:'nearest', inline:'nearest'});
        const hit = ownHit(input, labels, ...centerOf(label.getBoundingClientRect()));
        if (!interactiveHit(label, hit)) return {label, position:null};
      }
      return false;
    }
    const [x, y] = centerOf(box);
    const hit = ownHit(input, labels, x, y);
    if (!hit && (!labels.length || getComputedStyle(input).visibility !== 'visible')) return false;
    const label = labels.find(label => hit && label.contains(hit));
    if (!label || hit === input || interactiveHit(label, hit)) return null;
    const bounds = label.getBoundingClientRect();
    if (x < bounds.left || y < bounds.top || x >= bounds.right || y >= bounds.bottom) return null;
    return {label, position:{x:x-bounds.left-label.clientLeft, y:y-bounds.top-label.clientTop}};
  };
  const ownsVisibleContent = (el, renderOnly = false) => ownedElements(el).some(
    owned => renderOnly ? renderedVisible(owned, false) : visible(owned, false));
  const renderedVisible = (el, includeOwned = true) => {
    if (!el.isConnected || renderHiddenAncestor(el)) return false;
    const style = getComputedStyle(el);
    if (style.display === 'contents') return contentsShow(el, true) || (includeOwned && ownsVisibleContent(el, true));
    if (style.visibility !== 'visible') return false;
    const drawn = boxHasArea(el) || labelShows(el, style);
    return drawn || (includeOwned && ownsVisibleContent(el, true));
  };
  const visible = (el, includeOwned = true) => {
    if (!el.isConnected || !inActiveModal(el) || hiddenAncestor(el)) return false;
    const style = getComputedStyle(el);
    if (style.display === 'contents') return contentsShow(el, false) || (includeOwned && ownsVisibleContent(el, false));
    if (style.visibility !== 'visible') return false;
    const drawn = boxHasArea(el) || labelShows(el, style);
    return drawn || (includeOwned && ownsVisibleContent(el, false));
  };
  const matchesContext = (el, context) => {
    const parent = elements.get(context.id)?.deref();
    const contextParent = node => {
      const edge = observedOwners.get(node);
      if (edge && ownershipTargets(edge.owner, edge.limit).nodes.includes(node) && visible(edge.owner)) return edge.owner;
      return flatParentOf(node);
    };
    const seen = new Set([el]);
    for (let p = contextParent(el); p && !seen.has(p); p = contextParent(p)) {
      if (p === parent) {
        return testIdOf(p) === context.test_id &&
          role(p, scrollable(p)) === context.role && accessibleName(p, context.role) === context.name;
      }
      seen.add(p);
    }
    return false;
  };
  // Child document coordinates start at the content box, inside border and padding.
  const frameBox = el => {
    const rect = el.getBoundingClientRect(), style = getComputedStyle(el);
    const sx = el.offsetWidth ? rect.width / el.offsetWidth : 1;
    const sy = el.offsetHeight ? rect.height / el.offsetHeight : 1;
    const left = parseFloat(style.paddingLeft) || 0, top = parseFloat(style.paddingTop) || 0;
    const right = parseFloat(style.paddingRight) || 0, bottom = parseFloat(style.paddingBottom) || 0;
    return {x:rect.x + (el.clientLeft + left) * sx, y:rect.y + (el.clientTop + top) * sy, sx, sy,
      width:Math.max(0, el.clientWidth - left - right) * sx,
      height:Math.max(0, el.clientHeight - top - bottom) * sy};
  };
  const frameSpace = (el, parent) => {
    const box = frameBox(el);
    parent ??= {x:0, y:0, sx:1, sy:1, left:0, top:0, right:innerWidth, bottom:innerHeight};
    const x = parent.x + box.x * parent.sx, y = parent.y + box.y * parent.sy;
    return {x, y, sx:box.sx * parent.sx, sy:box.sy * parent.sy,
      left:Math.max(parent.left, x), top:Math.max(parent.top, y),
      right:Math.min(parent.right, x + box.width * parent.sx),
      bottom:Math.min(parent.bottom, y + box.height * parent.sy)};
  };
  const projectNode = (node, space) => {
    const b = node.bounds;
    const x = space.x + b.x * space.sx, y = space.y + b.y * space.sy;
    const width = b.width * space.sx, height = b.height * space.sy;
    const left = Math.max(space.left, x), top = Math.max(space.top, y);
    const right = Math.min(space.right, x + width), bottom = Math.min(space.bottom, y + height);
    node.in_viewport = right > left && bottom > top;
    node.bounds = node.in_viewport ? {x:left, y:top, width:right-left, height:bottom-top} : {x, y, width, height};
  };
  const projectOwnership = (nodes, candidates, maxEdges, owners, lookup) => {
    if (!candidates.length) return {nodes, truncated:false};
    const byId = new Map(nodes.map(node => [node.id, node]));
    const parent = node => byId.get(node.parent_id);
    const moved = new Set();
    let unlisted;
    const descendantsOf = target => {
      const node = byId.get(ids.get(target));
      if (node) return [node];
      if (!unlisted) {
        unlisted = new Map();
        for (const child of nodes) {
          for (let el = flatParentOf(lookup.get(child.id).deref()); el && !byId.has(ids.get(el)); el = flatParentOf(el)) {
            if (!unlisted.has(el)) unlisted.set(el, []);
            unlisted.get(el).push(child);
          }
        }
      }
      return unlisted.get(target) || [];
    };
    let edges = 0, truncated = false;
    for (const owner of candidates) {
      const ownerNode = byId.get(ids.get(owner));
      const limit = maxEdges - edges;
      const {nodes:targets, truncated:clipped} = ownershipTargets(owner, limit);
      truncated ||= clipped;
      edges += targets.length;
      for (const target of targets) {
        // Keep native descendants in place; refuse self-references and cycles.
        if (!target || target.ownerDocument !== owner.ownerDocument || owners.has(target) ||
            inside(target, owner) || inside(owner, target)) continue;
        for (const node of descendantsOf(target)) {
          if (moved.has(node) || inside(ownerNode, node, parent)) continue;
          node.parent_id = ownerNode.id;
          moved.add(node);
          owners.set(target, {owner, limit});
        }
      }
    }
    if (!moved.size) return {nodes, truncated};
    const children = new Map();
    const add = node => {
      if (!children.has(node.parent_id)) children.set(node.parent_id, []);
      children.get(node.parent_id).push(node);
    };
    for (const node of nodes) if (!moved.has(node)) add(node);
    for (const node of moved) add(node);
    const ordered = [], stack = (children.get(null) || []).reverse();
    while (stack.length) {
      const node = stack.pop();
      ordered.push(node);
      const siblings = children.get(node.id) || [];
      for (let index = siblings.length - 1; index >= 0; index--) stack.push(siblings[index]);
    }
    return {nodes:ordered, truncated};
  };
  const scanDocument = ({maxNodes=200,maxElements=10000,root=null,replace=true,space=null,queryLabel=false}={}) => {
    const staged = new Map();
    const owners = new WeakMap();
    const modal = activeModal();
    const start = modal && (!root || inside(modal, root)) ? modal : root || document.documentElement;
    const nodes = [], seen = new Set(), ownerCandidates = [], frameIds = [];
    const stack = start && (!modal || inside(start, modal)) && !hiddenAncestor(start) ? [[start, null, false]] : [];
    let visited=0, omittedSlots=false;
    while(stack.length && visited < maxElements && nodes.length < maxNodes) {
      const [el, parent_id, siblings, nativeOption]=stack.pop(); visited++;
      // Iterate lazily: even a root with millions of children is bounded.
      if (siblings && el.nextElementSibling) stack.push([el.nextElementSibling, parent_id, true]);
      if (seen.has(el) || el.matches(skippedTags)) continue;
      seen.add(el);
      const style = getComputedStyle(el);
      if (hidesSubtree(el, style)) continue;
      let childParent = parent_id;
      const drawn = style.display === 'contents' ? contentsShow(el, false) : boxHasArea(el) || labelShows(el, style);
      const shown = nativeOption || drawn || ownsVisibleContent(el, false);
      let select = null;
      if (shown && (nativeOption || style.display === 'contents' || style.visibility === 'visible')) {
        const axes = scrollable(el, style);
        const r = role(el, axes);
        const presentational = r === 'presentation' || r === 'none';
        const effectiveRole = presentational && (axes || el.hasAttribute(testIdAttribute))
          ? (el.tagName === 'IMG' ? 'img' : 'generic')
          : (presentational
            ? (el.tagName !== 'IMG' && !el.children.length && clean(el.textContent) ? 'text' : '')
            : r);
        if (effectiveRole && (!inlineTextRoles.has(effectiveRole) || el.hasAttribute(testIdAttribute) ||
            el.matches('[aria-label], [aria-labelledby], [title], [tabindex], [onclick]') ||
            typeof el.onclick === 'function' || !readInParentLine(el))) {
          let id=ids.get(el);
          if (!id) {id=`${documentId}:${++next}`; ids.set(el,id);}
          staged.set(id,new WeakRef(el));
          if (el.tagName === 'SELECT') select = selectOptions(el);
          nodes.push({id,parent_id,...describe(el, axes, effectiveRole),
            ...(queryLabel ? {labels:labelsOf(el)} : {}),
            ...(select ? summarizeOptions(el, select) : {}),
            ...(nativeOption ? {native_option:true} : {})});
          childParent = id;
          if (hasOwnership(el)) ownerCandidates.push(el);
          if (el.tagName === 'IFRAME' && !skipsContent(style) && boxHasArea(el)) frameIds.push(id);
        }
      }
      if (skipsContent(style) || el.matches(opaqueTags) || (!shown && el.matches('iframe,select'))) continue;
      if (select) {
        for (let index = select.choices.length - 1; index >= 0; index--) {
          stack.push([select.choices[index], childParent, false, true]);
        }
        continue;
      }
      if (closedDetails(el)) {
        const summary = firstSummary(el);
        if (summary) stack.push([summary, childParent, false]);
        continue;
      }
      const shadow=el.shadowRoot || roots.get(el);
      const children = el.tagName === 'SLOT' ? el.assignedElements() : [];
      if (children.length || (el.tagName === 'SLOT' && el.assignedNodes().length)) {
        omittedSlots ||= children.length > maxElements;
        for (let index = Math.min(children.length, maxElements); index > 0; index--) {
          stack.push([children[index - 1], childParent, false]);
        }
      } else if (!shadow && el.firstElementChild) stack.push([el.firstElementChild, childParent, true]);
      if (shadow?.firstElementChild) stack.push([shadow.firstElementChild, childParent, true]);
    }
    if (space) for (const node of nodes) projectNode(node, space);
    const projected = projectOwnership(nodes, ownerCandidates, maxElements, owners, staged);
    projectControls(projected.nodes, staged);
    const lookup = replace ? elements : search;
    lookup.clear();
    for (const [id, ref] of staged) lookup.set(id, ref);
    if (replace) observedOwners = owners;
    return {nodes:projected.nodes,truncated:omittedSlots || stack.length>0 || projected.truncated,
      visited,document:documentId,title:document.title,frameIds,
      modal:!!modal,root_id:root ? ids.get(root) || null : null};
  };
  const scan = options => {
    const previous = scanModal;
    scanModal = activeModal();
    try { return scanDocument(options); }
    finally { scanModal = previous; }
  };
  const LABELABLE_SELECTOR = 'button,input:not([type=hidden i]),meter,output,progress,select,textarea,[role],[aria-label],[aria-labelledby],[contenteditable]';
  const searchRoots = root => {
    if (!sawClosedRoot) return [root];
    const closed = [root];
    const visit = scope => {
      const hosts = scope.nodeType === 1 ? [scope, ...scope.querySelectorAll('*')] : scope.querySelectorAll('*');
      for (const host of hosts) {
        const shadow = host.shadowRoot || roots.get(host);
        if (!shadow) continue;
        if (shadow.mode === 'closed') closed.push(shadow);
        visit(shadow);
      }
    };
    visit(root);
    return closed;
  };
  const query = (root, target) => {
    if (target.closedOnly && !sawClosedRoot) return [];
    const by = target.by, exact = target.exact !== false;
    const stripGlyphs = by === 'role';
    const normalize = value => String(value ?? '')
      .replace(stripGlyphs ? /[\s\p{Co}]+/gu : /\s+/g, ' ').trim();
    const expected = normalize(by === 'role' ? target.name : target.value);
    const pattern = target.pattern === undefined ? null : new RegExp(target.pattern, target.flags);
    const matches = value => pattern
      ? pattern.test(by === 'display_value' ? normalize(value) : String(value ?? ''))
      : (exact ? normalize(value) === expected : normalize(value).toLowerCase().includes(expected.toLowerCase()));
    const hits = [], candidates = new Set();
    const previous = scanModal;
    scanModal = activeModal();
    let cssError = false;
    const visit = (scope, closed) => {
      if (by === 'css' && (!target.closedOnly || closed)) {
        try { hits.push(...scope.querySelectorAll(target.value)); }
        catch { cssError = true; return; }
      }
      const ownShadow = scope.nodeType === 1 ? (scope.shadowRoot || roots.get(scope)) : null;
      if (ownShadow) {
        visit(ownShadow, closed || ownShadow.mode === 'closed');
        if (cssError) return;
      }
      for (const el of scope.querySelectorAll('*')) {
        if (!target.closedOnly || closed) {
          if (by === 'test_id') {
            const id = el.getAttribute(testIdAttribute);
            if (id !== null && (pattern ? pattern.test(id) : id === target.value)) hits.push(el);
          }
          if (by === 'display_value' && !isSecureField(el) &&
              el.matches('input:not([type=checkbox i],[type=radio i],[type=hidden i],[type=file i]),textarea,select') &&
              matches(el.value)) hits.push(el);
          if (by === 'placeholder' && matches(el.getAttribute('placeholder') || placeholderOf(el, role(el, '')))) hits.push(el);
          if (by === 'label' && el.matches(LABELABLE_SELECTOR) && labelsOf(el).some(matches)) hits.push(el);
          if (by === 'role' && visible(el)) {
            const actual = role(el, '');
            if (actual === (target.value === 'image' ? 'img' : target.value) &&
                (target.name === undefined || matches(accessibleName(el, actual)))) hits.push(el);
          }
          if (by === 'text' && renderedVisible(el) && matches(renderedText(el))) candidates.add(el);
        }
        const shadow = el.shadowRoot || roots.get(el);
        if (shadow) {
          visit(shadow, closed || shadow.mode === 'closed');
          if (cssError) return;
        }
      }
    };
    try {
      visit(root, false);
      if (cssError) return [];
      if (candidates.size) {
        const ancestors = new Set();
        for (const el of candidates) {
          for (let parent = flatParentOf(el); parent && !ancestors.has(parent); parent = flatParentOf(parent)) {
            if (candidates.has(parent)) ancestors.add(parent);
          }
        }
        hits.push(...[...candidates].filter(el => !ancestors.has(el)));
      }
      return hits;
    } finally { scanModal = previous; }
  };
  const locatorReads = new WeakMap();
  const recordLocatorRead = (el, {token, properties}) => {
    if (el.nodeType !== 1 || !el.isConnected) return [];
    const style = properties && getComputedStyle(el);
    const result = properties ? Object.fromEntries(properties.map(name => [name, style.getPropertyValue(name)])) : describe(el);
    locatorReads.set(el, {token, result});
    return [el];
  };
  const takeLocatorRead = (el, token) => {
    const read = locatorReads.get(el);
    if (read?.token !== token) return null;
    locatorReads.delete(el);
    return read.result;
  };
  const secureFields = root => {
    const fields = [], scopes = [root];
    while (scopes.length) {
      const scope = scopes.pop();
      if (isSecureField(scope)) fields.push(scope);
      const ownShadow = scope.shadowRoot || roots.get(scope);
      if (ownShadow) scopes.push(ownShadow);
      for (const el of scope.querySelectorAll('*')) {
        if (isSecureField(el)) fields.push(el);
        const shadow = el.shadowRoot || roots.get(el);
        if (shadow) scopes.push(shadow);
      }
    }
    return fields;
  };
  const hideCaret = () => {
    if (typeof CSSStyleSheet === 'undefined') return () => {};
    const sheet = new CSSStyleSheet();
    sheet.replaceSync('input, textarea, [contenteditable] { caret-color: transparent !important; }');
    const adopted = [];
    const visit = root => {
      if (!('adoptedStyleSheets' in root)) return;
      adopted.push(root);
      root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
      for (const el of root.querySelectorAll('*')) {
        const shadow = el.shadowRoot || roots.get(el);
        if (shadow) visit(shadow);
      }
    };
    visit(document);
    return () => {
      for (const root of adopted) {
        root.adoptedStyleSheets = root.adoptedStyleSheets.filter(other => other !== sheet);
      }
    };
  };
  Object.defineProperty(globalThis,key,{value:{
    secureFields, isSecureField, markSecretField: el => secretFields.add(el), offeredOption, hideCaret,
    setTestIdAttribute:name => { if (name) testIdAttribute = name; },
    registerClosedRoot:root => { sawClosedRoot = true; roots.set(root.host, root); },
    scan, query, searchRoots, describe, visible, renderedVisible, matchesContext, recordLocatorRead, takeLocatorRead, focusedElement, focusedInput, checkState, clickStandIn, activeModal, inside, inActiveModal, flatParentOf,
    elementAt, pointOwner, frameSpace, frameBox, idOf:el => ids.get(el),
    resolve:(id, searched) => (searched ? search : elements).get(id)?.deref() || null,
  },configurable:false});
})
