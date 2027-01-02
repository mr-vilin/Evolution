import type { ReactNode } from 'react';
import type { RunTimeLayoutConfig } from '@umijs/max';
import { Link } from '@umijs/max';
import { Button, ConfigProvider, Space, theme } from 'antd';
import Icon, { ApartmentOutlined, ShopOutlined, CloudOutlined, BgColorsOutlined, BookOutlined, SettingOutlined, InfoCircleOutlined, QuestionCircleOutlined, GlobalOutlined, RobotOutlined, ExportOutlined, WechatOutlined } from '@ant-design/icons';
import { AdminActions } from './components/AdminActions';
import { useWorkspaceSettings } from './components/WorkspaceSettings';
import { Providers } from './components/Providers';
import { useThemeColors } from './theme/ThemeProvider';
import { PageErrorBoundary } from './components/PageErrorBoundary';
import settings from '../config/defaultSettings';
import { findExternalSite } from '../config/externalSites';
import { themeLogoUrl } from './branding/logo';
import { buildInfo } from './buildInfo';
import './styles.css';
import './responsive.css';
import './workspace.css';

function BrainSvg() {
  const hemisphere = 'M12 5a3 3 0 0 0-6 0 4 4 0 0 0-3 5.5 4.5 4.5 0 0 0 1.5 7.7A3.8 3.8 0 0 0 12 18M6 5q0 2 1.7 2.8M3 10.5q2-1 3.8.6M4.5 18.2q0-2 2.2-2.8M12 13q-3 0-3 3';
  return <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 5v13" />
    <path d={hemisphere} />
    <path d={hemisphere} transform="translate(24 0) scale(-1 1)" />
  </svg>;
}

export function rootContainer(container: ReactNode) {
  return <Providers>{container}</Providers>;
}

export const layout: RunTimeLayoutConfig = () => {
  const preferences = useWorkspaceSettings();
  const { colors } = useThemeColors();
  const { token } = theme.useToken();
  return {
    ...settings,
    ...preferences.settings,
    logo: <img src={themeLogoUrl(colors.primary)} alt="" />,
    colorPrimary: colors.primary,
    token: {
      bgLayout: colors.canvas,
      header: { colorBgHeader: colors.primary, colorBgScrollHeader: colors.primary, colorHeaderTitle: token.colorTextLightSolid, colorTextMenu: token.colorTextLightSolid, colorTextMenuSecondary: token.colorTextLightSolid, colorTextRightActionsItem: token.colorTextLightSolid, colorBgRightActionsItemHover: token.colorPrimaryHover },
      sider: { colorMenuBackground: colors.surface, colorTextMenu: colors.text, colorTextMenuSecondary: colors.muted, colorTextMenuTitle: colors.text, colorMenuItemDivider: colors.line, colorBgCollapsedButton: colors.surface, colorTextCollapsedButton: colors.muted, colorBgMenuItemSelected: token.colorPrimaryBg, colorTextMenuSelected: colors.primary, colorTextSubMenuSelected: colors.primary, colorBgMenuItemHover: token.colorFillAlter },
      pageContainer: { colorBgPageContainer: colors.canvas, colorBgPageContainerFixed: colors.surface },
    },
    ErrorBoundary: PageErrorBoundary,
    actionsRender: () => [<ConfigProvider key="admin" theme={{ components: { Button: { textTextColor: token.colorTextLightSolid, textTextHoverColor: token.colorTextLightSolid, textTextActiveColor: token.colorTextLightSolid, textHoverBg: token.colorPrimaryHover, colorBgTextActive: token.colorPrimaryActive } } }}><Space className="workspace-actions" size={0}><Button type="text" aria-label="布局设置" title="布局设置" icon={<SettingOutlined />} onClick={preferences.open} /><Link aria-label="系统信息" title="系统信息" to="/system-info"><Button type="text" aria-label="系统信息" icon={<InfoCircleOutlined />} /></Link><Button type="text" aria-label="官方参考帮助" title="官方参考帮助" icon={<QuestionCircleOutlined />} href="https://pro.ant.design/zh-CN/" target="_blank" rel="noopener noreferrer" /><AdminActions /></Space></ConfigProvider>],
    rightContentRender: false,
    menuDataRender: (items) => {
      const organization = items.filter(item => ['/organization', '/sync', '/feishu-events', '/logs', '/organization-config'].includes(item.path ?? '') || item.path?.startsWith('/employees/') || item.path?.startsWith('/sync/jobs/') || item.path?.startsWith('/feishu-events/'));
      const stores = items.filter(item => item.path === '/stores');
      const tencent = items.filter(item => item.path?.startsWith('/tencent/'));
      const system = items.filter(item => ['/settings', '/system-info', '/jd/authorizations'].includes(item.path ?? ''));
      const wechat = items.filter(item => item.path === '/wechat/miniprograms');
      const thirdParty = items.filter(item => item.path?.startsWith('/third-party/'));
      const aiTools = items.filter(item => item.path === '/svg-inspections' || item.path?.startsWith('/ai-tools/'))
        .map(item => item.path === '/svg-inspections' ? { ...item, icon: <Icon component={BrainSvg} /> } : item);
      const examples = items.filter(item => item.path?.startsWith('/examples/'));
      const standards = items.filter(item => item.path?.startsWith('/ui-standards/'));
      return [
        { path: '/organization-management', name: '组织管理', icon: <ApartmentOutlined />, children: organization },
        { path: '/store-management', name: '门店管理', icon: <ShopOutlined />, children: stores },
        { path: '/wechat', name: '微信小程序', icon: <WechatOutlined />, children: wechat },
        { path: '/tencent-management', name: '腾讯云管理', icon: <CloudOutlined />, children: tencent },
        { path: '/system', name: '系统管理', icon: <SettingOutlined />, children: system },
        { path: '/third-party', name: '第三方系统', icon: <GlobalOutlined />, children: thirdParty },
        { path: '/ai-tools', name: 'AI工具', icon: <RobotOutlined />, children: aiTools },
        { path: '/ui-standards', name: 'UI标准', icon: <BgColorsOutlined />, children: standards },
        { path: '/examples', name: '参考案例', icon: <BookOutlined />, children: examples },
      ];
    },
    // ProLayout 默认只绘制一级图标，二级页面保留原菜单 DOM 并补上路由图标。
    menuItemRender: (item, dom) => {
      const content = <span className="workspace-menu-leaf"><span className="workspace-menu-leaf-icon" aria-hidden="true">{item.icon}</span>{dom}</span>;
      const site = findExternalSite(item.path);
      if (site && 'brand' in site) return <Link to={site.path} onClick={item.isMobile ? item.onClick : undefined}>
        <span className="workspace-external-menu">
          {content}
          <span className="workspace-external-menu-indicator" title="需在浏览器中打开" aria-hidden="true"><ExportOutlined /></span>
        </span>
      </Link>;
      if (site) return <Link to={site.path} onClick={item.onClick}>{content}</Link>;
      return item.path ? <Link to={item.path} onClick={item.isMobile ? item.onClick : undefined}>{content}</Link> : content;
    },
    menuFooterRender: (props) => props?.collapsed ? null : <div className="workspace-menu-version">版本 V {buildInfo.version}</div>,
    links: [],
    footerRender: false,
    breadcrumbRender: false,
  };
};
