export const byId = id => document.getElementById(id);
export const percentage = value => value == null ? '—' : `${(value * 100).toFixed(1)}%`;

export function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  if (className) node.className = className;
  return node;
}

export function options(select, values, placeholder, chosen) {
  const current = chosen ?? select.value;
  select.replaceChildren(new Option(placeholder, ''), ...values.map(item => new Option(item.label, item.id)));
  if (values.some(item => item.id === current)) select.value = current;
}

export function table(headers, rows) {
  const grid = el('table');
  const head = grid.createTHead().insertRow();
  headers.forEach(value => head.append(el('th', value)));
  const body = grid.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? '—';
    }
  }
  const scroll = el('div', null, 'table-scroll');
  scroll.append(grid);
  return scroll;
}
