// AccName text alternatives over the rendered tree, including tracked shadow roots.
(helpers => {
  const {roleOf, childrenOf, ownedBy, hiddenByAncestor, styleHides, internalsOf,
    secure, skip, editingHost, closedDetails, firstSummary} = helpers;
  const space = text => String(text ?? '').replace(/\s+/g, ' ').trim();
  const clean = text => space(text).slice(0, 512);
  const shown = text => clean(text.replace(/\p{Co}/gu, ' '));
  const contentRoles = new Set(['button','cell','checkbox','columnheader','gridcell','heading','link',
    'menuitem','menuitemcheckbox','menuitemradio','option','radio','row','rowheader','switch','tab','tooltip','treeitem']);
  const textRoles = new Set(['caption','code','contentinfo','definition','deletion','emphasis','generic','insertion','list',
    'listitem','mark','none','paragraph','presentation','region','rowgroup','section','strong','subscript','superscript',
    'table','term','text','time']);
  const agentContentRoles = new Set(['alert','listitem','status']);
  const ranges = new Set(['slider','spinbutton','progressbar','meter','scrollbar']);
  const captions = {FIELDSET:'legend', FIGURE:'figcaption', TABLE:'caption'};
  const opaque = 'input,textarea,select,script,style,template';
  const placeholderInputs = ['text','password','number','search','tel','email','url'];

  const createWalk = (subject, accessible = true) => ({
    subject, accessible, referenced:false, hidden:false, fromContent:false, visited:new Set(), budget:{nodes:512},
  });
  const attr = (el, name, property) => el.getAttribute(name) ?? internalsOf(el)?.[property];
  const titleOf = el => space(el.getAttribute('title'));
  const isHidden = (el, style = getComputedStyle(el)) => styleHides(el, style) ||
    style.visibility !== 'visible' || style.contentVisibility === 'hidden';
  const relations = (el, attribute, property) => {
    const reflected = el[property];
    if (reflected?.length) return reflected;
    const raw = el.getAttribute(attribute);
    if (raw === null) return internalsOf(el)?.[property] ?? [];
    const root = el.getRootNode();
    return raw.slice(0, 16384).trim().split(/[ \t\n\f\r]+/).filter(Boolean)
      .map(id => root.getElementById?.(id)).filter(Boolean);
  };
  const ariaLabelOf = el => el.tagName === 'SLOT' ? '' : space(attr(el, 'aria-label', 'ariaLabel'));
  const associatedLabels = el => {
    if (el.labels) return Array.from(el.labels);
    try {
      return Array.from(internalsOf(el)?.labels || []);
    } catch (error) {
      // Non-form-associated custom elements can still provide ARIA via internals.
      if (error.name !== 'NotSupportedError') throw error;
      return [];
    }
  };
  const svgChildOf = (el, tag) => el instanceof SVGElement &&
    Array.from(el.children).find(child => child.localName === tag);

  const cssText = (el, value) => {
    const tokens = [];
    const token = /\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[-\w]+\((?:[^()"']|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')*\)|\/|[-\w]+)/gy;
    let match, end = 0;
    while ((match = token.exec(value)) !== null) {
      tokens.push(match[1]);
      end = token.lastIndex;
    }
    if (value.slice(end).trim()) return '';
    let text = '';
    for (const part of tokens.slice(tokens.lastIndexOf('/') + 1)) {
      const attribute = /^attr\(\s*([-\w]+)\s*\)$/.exec(part);
      if (attribute) text += el.getAttribute(attribute[1]) ?? '';
      else if (part.startsWith('"') || part.startsWith("'")) {
        text += part.slice(1, -1).replace(/\\([0-9a-fA-F]{1,6})\s?|\\(.)/g, (_all, hex, char) => {
          if (hex === undefined) return char;
          const code = Number.parseInt(hex, 16);
          return code === 0 || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff) ? '\uFFFD' : String.fromCodePoint(code);
        });
      } else return '';
    }
    return text;
  };
  const generated = (el, pseudo) => {
    const style = getComputedStyle(el, pseudo);
    if (style.display === 'none' || style.visibility !== 'visible') return '';
    const text = cssText(el, style.content);
    if (!text) return '';
    return style.display === 'inline' ? text : ` ${text} `;
  };

  const relatedText = (el, attribute, property, walk, depth) => {
    if (walk.referenced) return '';
    const names = [];
    let length = 0;
    for (const target of relations(el, attribute, property)) {
      if (walk.budget.nodes <= 0 || length > 1024) break;
      const value = alternative(target, {...walk, referenced:true, referenceOwner:el, fromContent:false,
        hidden:isHidden(target) || hiddenByAncestor(target)}, depth + 1, true);
      names.push(value);
      length += value.length + 1;
    }
    const text = names.join(' ');
    return clean(text) || (text ? ' ' : '');
  };

  const ownedMatches = (el, selector) => {
    const matches = new Set(el.querySelectorAll(selector));
    for (const node of ownedBy(el)) {
      if (node.matches(selector)) matches.add(node);
      for (const child of node.querySelectorAll(selector)) matches.add(child);
    }
    return [...matches];
  };
  const embeddedValue = (el, role, walk, depth) => {
    // A self-reference reads the control's own author label, never its value.
    if (el === walk.subject || el === walk.referenceOwner) return null;
    if (secure(el)) return '';
    if (role === 'textbox' || role === 'searchbox') {
      return el.matches('input,textarea') ? clean(el.value) : renderedText(el);
    }
    if (role === 'combobox' || role === 'listbox') {
      if (el.matches('select')) {
        const selected = Array.from(el.selectedOptions).slice(0, 32);
        if (!selected.length && el.options.length) selected.push(el.options[0]);
        return clean(selected.map(option => option.label).join(' '));
      }
      const listbox = role === 'listbox' ? el : ownedMatches(el, '[role],select').find(node => roleOf(node) === 'listbox');
      const selected = listbox ? ownedMatches(listbox, '[aria-selected="true" i]').filter(node => roleOf(node) === 'option') : [];
      if (!selected.length) return el.matches('input') ? clean(el.value) : '';
      return clean(selected.slice(0, 32).map(option => alternative(option, {...walk, fromContent:false}, depth + 1, true)).join(' '));
    }
    if (ranges.has(role)) {
      return clean(attr(el, 'aria-valuetext', 'ariaValueText') ?? attr(el, 'aria-valuenow', 'ariaValueNow') ?? el.getAttribute('value'));
    }
    return role === 'menu' ? '' : null;
  };

  const nativeLabel = (el, walk, depth, asDescendant) => {
    if (el.matches('img,area,input[type=image]')) {
      const alt = el.getAttribute('alt');
      if (alt !== null && (alt.trim() || !el.matches('input[type=image]'))) return space(alt) || titleOf(el);
    }
    const svgTitle = svgChildOf(el, 'title');
    if (svgTitle && (asDescendant || (!el.matches('svg[role=none i],svg[role=presentation i]') &&
        !['none','presentation'].includes(roleOf(el))))) return space(svgTitle.textContent);
    if (el.matches('input')) {
      if (asDescendant && ['button','submit','reset'].includes(el.type)) return null;
      if (el.type === 'image') return titleOf(el) || 'Submit';
      if (['button','submit','reset'].includes(el.type)) {
        return space(el.value) || ({submit:'Submit', reset:'Reset'})[el.type] || null;
      }
    }
    if (el.matches('option')) return space(el.getAttribute('label')) || null;
    if (el.matches('optgroup')) return space(el.label) || null;
    const caption = captions[el.tagName] && el.querySelector(`:scope > ${captions[el.tagName]}`);
    if (caption && (!asDescendant || (walk.fromContent && el.tagName !== 'TABLE' &&
        !contentRoles.has(roleOf(el)) && !textRoles.has(roleOf(el))))) {
      const label = alternative(caption, {...walk, fromContent:false}, depth + 1, true);
      if (label) return label;
    }
    return null;
  };

  const labelsText = (el, walk, depth) => {
    walk.visited.add(el);
    let text = '';
    for (const label of associatedLabels(el)) {
      if (walk.budget.nodes <= 0 || text.length > 1024) break;
      if (walk.visited.has(label) || hiddenByAncestor(label) || isHidden(label)) continue;
      walk.visited.add(label);
      const branch = {...walk, fromContent:false};
      text += ` ${contents(label, branch, depth + 1)}`;
    }
    return clean(text);
  };

  const contents = (el, walk, depth, visible = true) => {
    if (depth > 32 || walk.budget.nodes <= 0 || secure(el)) return '';
    const style = getComputedStyle(el);
    const pseudo = walk.accessible && visible && style.contentVisibility !== 'hidden';
    let text = pseudo ? `${style.display.includes('list-item') ? generated(el, '::marker') : ''}${generated(el, '::before')}` : '';
    if (walk.hidden || style.contentVisibility !== 'hidden') {
      const summary = closedDetails(el) && !walk.hidden ? firstSummary(el) : null;
      const children = closedDetails(el) && !walk.hidden ? (summary ? [summary] : []) : childrenOf(el);
      for (const child of children) {
        if (walk.budget.nodes <= 0 || text.length > 1024) break;
        if (child.nodeType === Node.TEXT_NODE && (visible || walk.hidden)) {
          walk.budget.nodes--;
          text += child.textContent.slice(0, 1024);
        }
        if (!(child instanceof Element)) continue;
        const style = getComputedStyle(child);
        const value = alternative(child, walk, depth + 1, false, style);
        const block = child.tagName === 'BR' || !['inline', 'contents'].includes(style.display);
        text += block && (value || !skip(child) && !styleHides(child, style)) ? ` ${value} ` : value;
      }
    }
    if (pseudo && text.length <= 1024) text += generated(el, '::after');
    for (const node of ownedBy(el)) {
      if (walk.budget.nodes <= 0 || text.length > 1024) break;
      if (!walk.hidden && hiddenByAncestor(node)) continue;
      text += ` ${alternative(node, walk, depth + 1, true)}`;
    }
    return text.slice(0, 1024);
  };

  function alternative(el, walk, depth, forceContent, style = getComputedStyle(el)) {
    if (depth > 32 || --walk.budget.nodes < 0 || walk.visited.has(el) || skip(el)) return '';
    if (!walk.hidden && styleHides(el, style)) return '';
    if (!walk.hidden && style.visibility !== 'visible') {
      walk.visited.add(el);
      return contents(el, walk, depth, false);
    }
    const reference = relatedText(el, 'aria-labelledby', 'ariaLabelledByElements', walk, depth);
    walk.visited.add(el);
    if (reference) return reference;
    const role = roleOf(el);
    if (walk.accessible) {
      const value = embeddedValue(el, role, walk, depth);
      if (value !== null) return value;
    }
    const author = ariaLabelOf(el);
    if (author) return author;
    if (secure(el)) return '';
    const label = labelsText(el, walk, depth);
    if (label) return label;
    const native = nativeLabel(el, walk, depth, true);
    if (native !== null) return native;
    if (el.matches(opaque)) return '';
    const contentAllowed = !role || contentRoles.has(role) || textRoles.has(role) || el.matches('address');
    return (forceContent || !walk.fromContent || contentAllowed ? contents(el, walk, depth) : '') || titleOf(el);
  }

  const renderedText = el => {
    const walk = (node, depth) => {
      if (depth > 32 || --budget < 0) return '';
      if (node.nodeType === Node.TEXT_NODE) {
        const parent = node.parentElement || node.getRootNode().host;
        return parent && getComputedStyle(parent).visibility === 'visible' ? node.textContent : '';
      }
      if (!(node instanceof Element) || skip(node) || secure(node)) return '';
      const style = getComputedStyle(node);
      if (styleHides(node, style) || style.contentVisibility === 'hidden') return '';
      const children = closedDetails(node) ? [firstSummary(node)].filter(Boolean) : childrenOf(node);
      let text = '';
      for (const child of children) {
        if (budget <= 0 || text.length > 1024) break;
        text += walk(child, depth + 1);
      }
      const block = node.tagName === 'BR' || !['inline', 'contents'].includes(style.display);
      return block ? ` ${text} ` : text;
    };
    let budget = 512;
    return clean(walk(el, 0));
  };

  const placeholderOf = (el, role) => {
    const placeholderNamed = el.tagName === 'INPUT' ? placeholderInputs.includes(el.type) :
      el.tagName === 'TEXTAREA' || role === 'textbox' || role === 'searchbox';
    if (!placeholderNamed) return '';
    const hint = clean(el.getAttribute('placeholder')) || clean(attr(el, 'aria-placeholder', 'ariaPlaceholder'));
    if (hint || !editingHost(el)) return hint;
    const hostHint = clean(el.getAttribute('data-placeholder'));
    if (hostHint) return hostHint;
    const block = Array.from(el.querySelectorAll('[data-placeholder]')).find(block =>
      !space(block.textContent.replace(/\uFEFF/g, '')) && clean(block.getAttribute('data-placeholder')));
    return block ? clean(block.getAttribute('data-placeholder')) : '';
  };

  const nameOf = (el, role) => {
    const walk = createWalk(el);
    const reference = relatedText(el, 'aria-labelledby', 'ariaLabelledByElements', walk, 0);
    if (reference) return shown(reference) || clean(titleOf(el));
    const author = ariaLabelOf(el);
    if (author) return shown(author) || clean(titleOf(el));
    const labels = labelsText(el, createWalk(el), 0);
    if (labels) return shown(labels) || clean(titleOf(el));
    const native = nativeLabel(el, createWalk(el), 0, false);
    if (native !== null) return shown(native) || clean(titleOf(el));
    const fromContent = contentRoles.has(role);
    if ((fromContent || agentContentRoles.has(role)) && !el.matches(opaque)) {
      const content = contents(el, {...createWalk(el), fromContent, visited:new Set([el])}, 0);
      if (content) return shown(content) || clean(titleOf(el));
    }
    const title = titleOf(el);
    if (title) return clean(title);
    return placeholderOf(el, role);
  };

  const descriptionOf = (el, name) => {
    const reference = relatedText(el, 'aria-describedby', 'ariaDescribedByElements', createWalk(el), 0);
    const native = svgChildOf(el, 'desc')?.textContent || (el.matches('table') ? el.getAttribute('summary') : '');
    const description = shown(reference || space(attr(el, 'aria-description', 'ariaDescription')) || space(native) || titleOf(el));
    return description !== name ? description : '';
  };

  const labelsOf = el => [...new Set([
    ariaLabelOf(el),
    relatedText(el, 'aria-labelledby', 'ariaLabelledByElements', createWalk(el, false), 0),
    ...Array.from(relations(el, 'aria-labelledby', 'ariaLabelledByElements')).slice(0, 32).map(target =>
      alternative(target, {...createWalk(el, false), referenced:true, referenceOwner:el,
        hidden:isHidden(target) || hiddenByAncestor(target)}, 0, true)),
    ...associatedLabels(el).filter(label => !isHidden(label) && !hiddenByAncestor(label)).slice(0, 32)
      .map(label => contents(label, {...createWalk(el, false), visited:new Set([el, label])}, 0)),
  ].map(shown).filter(Boolean))];

  return {nameOf, descriptionOf, labelsOf, placeholderOf, renderedText};
})
