// 详情锚点条：hash 被路由占用（#runs），所以用按钮滚动定位而不是 <a href="#...">。
export interface SectionLink {id: string; label: string}

export function scrollToSection(id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  target.scrollIntoView({behavior: reduceMotion ? 'auto' : 'smooth', block: 'start'});
}

export function SectionNav({links}: {links: SectionLink[]}) {
  return <div className="section-nav run-section-nav" role="toolbar" aria-label="运行详情目录">
    {links.map(link => <button type="button" key={link.id} onClick={() => scrollToSection(link.id)}>{link.label}</button>)}
  </div>;
}
