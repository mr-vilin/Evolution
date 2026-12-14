import { useLocation } from '@umijs/max';
import { Button } from 'antd';
import { ExportOutlined } from '@ant-design/icons';
import { findExternalSite } from '../../config/externalSites';
import './ExternalSitePage.css';

const logos = {
  chatgpt: 'chatgpt.png',
  gemini: 'gemini.png',
  deepseek: 'deepseek.png',
  kimi: 'kimi.svg',
};

export default function ExternalSitePage() {
  const { pathname } = useLocation();
  const site = findExternalSite(pathname);
  if (!site) return null;

  const openInBrowser = <Button
    className="external-site-open"
    icon={<ExportOutlined />}
    href={site.url}
    target="_blank"
    rel="noopener noreferrer"
    aria-label="在浏览器中打开"
  >在浏览器中打开</Button>;

  if (!('brand' in site)) return <section className="external-site-page external-site-embedded" aria-label={site.name}>
    <iframe key={site.path} title={site.name} src={site.url} className="external-site-frame" referrerPolicy="no-referrer" />
    {openInBrowser}
  </section>;

  if (site.brand === 'zhunao') return <section className="external-site-page external-site-zhunao" aria-label={site.name}>
    <div className="external-site-zhunao-brand">
      <img className="external-site-zhunao-logo" src="/branding/external/baboman.png" alt="煲珠公" />
      <p>让每一份用心，<br />都有据可依。</p>
      <img className="external-site-zhunao-mascot" src="/branding/external/agong.png" alt="" />
    </div>
    <div className="external-site-zhunao-entry">
      <h1>珠脑 BI</h1>
      {openInBrowser}
    </div>
  </section>;

  return <section className={`external-site-page external-site-landing external-site-${site.brand}`} aria-label={site.name}>
    <div className="external-site-landing-brand">
      {site.brand !== 'default' && <img src={`/branding/external/${logos[site.brand]}`} alt="" />}
      <h1>{site.name}</h1>
    </div>
    {openInBrowser}
  </section>;
}
