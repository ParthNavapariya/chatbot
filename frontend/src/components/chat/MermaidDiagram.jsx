import { memo, useEffect, useState } from 'react';

const renderer = () => import('mermaid').then(({ default: mermaid }) => {
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    htmlLabels: false,
    suppressErrorRendering: true,
    maxTextSize: 10000,
  });
  return mermaid;
});

let library;

export default memo(function MermaidDiagram({ source }) {
  const [result, setResult] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        if (/^\s*---|%%\s*\{|\bclick\s/im.test(source)) throw new Error();
        library ??= renderer();
        const mermaid = await library;
        if (cancelled) return;
        const { svg } = await mermaid.render('diagram-' + crypto.randomUUID(), source);
        if (!cancelled) setResult({ source, svg });
      } catch {
        if (!cancelled) setResult({ source, svg: null });
      }
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [source]);

  if (result?.source !== source) return <small>Rendering diagram…</small>;
  if (!result.svg) return <pre><code>{source}</code></pre>;

  return <iframe className="response-diagram" title="Mermaid diagram" sandbox=""
    srcDoc={`<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'"><style>body{margin:0}svg{width:100%;height:auto}</style>${result.svg}`} />;
});
