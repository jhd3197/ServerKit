import { createElement } from 'react';

// Only components registered by the caller can be rendered.
export function Icon({ icons, name, fallback, label, ...props }) {
  const Glyph = Object.prototype.hasOwnProperty.call(icons, name) ? icons[name] : fallback;
  if (!Glyph) return null;
  return createElement(Glyph, { ...props, focusable: false, ...(label
    ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true }) });
}
