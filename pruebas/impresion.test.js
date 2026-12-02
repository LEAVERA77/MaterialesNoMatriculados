// Impresión sin hojas en blanco — node pruebas/impresion.test.js
//
// El bug: el CSS de impresión usaba `body * { visibility: hidden }` con el
// área de impresión en `position: absolute`. `visibility: hidden` NO saca los
// elementos del flujo, así que el navegador seguía paginando la app entera
// (~4000 px) y las siete ventanas, y después dibujaba el comprobante encima
// de la primera hoja. De ahí las hojas en blanco en el PDF.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const RAIZ = path.resolve(__dirname, '..');
const HTML = fs.readFileSync(path.join(RAIZ, 'index.html'), 'utf8');

let pasan = 0, fallan = 0;
const ok = (c, m) => { if (c) { pasan++; console.log('  \u2713 ' + m); } else { fallan++; console.log('  \u2717 ' + m); } };

const iniCss = HTML.indexOf('@media print {');
// el bloque termina con la llave que cierra el @media (el @page está adentro)
let nivel = 0, finCss = iniCss;
for (let i = iniCss; i < HTML.length; i++) {
  if (HTML[i] === '{') nivel++;
  else if (HTML[i] === '}') { nivel--; if (nivel === 0) { finCss = i + 1; break; } }
}
const CSS = HTML.slice(iniCss, finCss);

/** El CSS sin comentarios: así no se confunde lo que dice el comentario con el código. */
const CSS_SIN_COMENTARIOS = CSS.replace(/\/\*[\s\S]*?\*\//g, '');

console.log('\n\u2022 La causa está corregida');
ok(!/body \* \{\s*visibility: hidden/.test(CSS_SIN_COMENTARIOS),
   'ya no se usa "body * { visibility: hidden }" (sólo queda mencionado en el comentario)');
ok(!/visibility: hidden/.test(CSS_SIN_COMENTARIOS), 'no hay ningún visibility:hidden en el bloque de impresión');
ok(/\.container,/.test(CSS) && /\.modal-overlay,/.test(CSS), 'la app y las ventanas se ocultan');
ok(/\.toast,/.test(CSS), 'también los avisos flotantes');
ok(/#toast \{ display: none !important; \}/.test(CSS), 'el contenedor del toast');
ok(/#printArea \{[\s\S]{0,220}position: static;/.test(CSS),
   'el área de impresión ya no es absoluta: no se superpone');
ok(!/#printArea \{[\s\S]{0,220}position: absolute/.test(CSS), 'no queda ningún "position: absolute"');

console.log('\n\u2022 Sólo se imprime lo que corresponde');
ok(/display: none !important;/.test(CSS), 'se oculta con display:none (saca del flujo)');
ok(/#printArea \{[\s\S]{0,120}display: block !important;/.test(CSS),
   'el área de impresión es lo único visible');

console.log('\n\u2022 Nada se parte ni deja relleno');
ok(/#printArea \.receipt-footer,/.test(CSS) && /break-inside: avoid/.test(CSS),
   'el pie con la firma no se parte');
ok(/#printArea \.print-firmas,/.test(CSS), 'las firmas del ingreso tampoco');
ok(/#printArea > \*:last-child/.test(CSS), 'el último bloque no empuja otra hoja');
ok(/br:last-child \{ display: none; \}/.test(CSS), 'un <br> final no genera página vacía');
ok(/@page \{ size: A4; margin: 1\.5cm; \}/.test(CSS), 'la hoja sigue siendo A4');

console.log('\n\u2022 Un solo camino de impresión');
ok(/function imprimirBloque\(html, etiqueta\)/.test(HTML), 'existe imprimirBloque()');
ok(/window\.imprimirBloque = imprimirBloque;/.test(HTML), 'y queda disponible para la página');
ok(/if \(imprimiendo\) return;/.test(HTML), 'un doble clic no imprime dos veces');
ok(/if \(previo\) previo\.remove\(\);/.test(HTML), 'nunca quedan dos áreas de impresión');
ok(/addEventListener\('afterprint', limpiar\)/.test(HTML),
   'se limpia cuando el navegador TERMINÓ de imprimir');
ok(!/setTimeout\(\(\) => \{ printArea\.remove\(\); \}, 1000\)/.test(HTML),
   'ya no se borra con el temporizador fijo de 1 segundo');

[['imprimirComprobante', 'comprobante'], ['ingreso', 'ingreso'],
 ['stockTable', 'stock'], ['historyTable', 'movimientos']].forEach(function (par) {
  ok(new RegExp("imprimirBloque\\([^)]*'" + par[1] + "'").test(HTML), 'usa imprimirBloque: ' + par[1]);
});
ok((HTML.match(/window\.print\(\)/g) || []).length === 1, 'window.print() se llama en un solo lugar');

console.log('\n\u2022 El PDF del comprobante no trae páginas vacías');
const iniPdf = HTML.indexOf('function pdfTextoSeguro');
const finPdf = HTML.indexOf('async function compartirComprobantePdf');
const sb = { Blob: function (p) { this.partes = p; } };
vm.createContext(sb);
vm.runInContext(HTML.slice(iniPdf, finPdf) + ';this.c=construirPdfComprobante;', sb);

function analizar(nItems, largo) {
  const c = { operacion: 'retiro', fechaHora: '02/12/2026 10:15',
    datos: { usuario: 'VERA', legajo: '10246', uso: 'Mantenimiento', items: [] } };
  for (let i = 0; i < nItems; i++) {
    c.datos.items.push({ material: largo ? 'M'.repeat(200) : 'Material ' + (i + 1), cantidad: i + 1, unidad: 'u.' });
  }
  const pdf = sb.c(c).partes[0];
  const streams = [...pdf.matchAll(/stream\n([\s\S]*?)\nendstream/g)].map(m => m[1]);
  return { paginas: streams.length, lineas: streams.map(s => (s.match(/Tj/g) || []).length) };
}

[0, 1, 20, 44, 45, 90, 200].forEach(function (n) {
  const r = analizar(n, false);
  ok(r.lineas.every(l => l > 0), n + ' ítems → ' + r.paginas + ' página(s), ninguna en blanco');
});
ok(analizar(5, true).lineas.every(l => l > 0), 'con nombres larguísimos tampoco');
ok(analizar(45, false).paginas === 2, '45 ítems ocupan 2 páginas, sin agregar una tercera');

console.log('\n\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500');
console.log('Pruebas de impresión: ' + pasan + ' correctas, ' + fallan + ' fallidas');
process.exit(fallan ? 1 : 0);
