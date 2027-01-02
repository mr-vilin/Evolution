import type { ReactNode } from 'react';
import { PageContainer } from '@ant-design/pro-components';

export function PageHeader({ title, subTitle, description, extra, children, className }: { className?: string; title: ReactNode; subTitle?: ReactNode; description?: string; extra?: ReactNode; children?: ReactNode; area?: '组织管理' | '门店管理' | '腾讯云管理' | '系统管理' | 'AI工具' | '参考案例' }) {
  return <PageContainer className={['page-heading', className].filter(Boolean).join(' ')} ghost title={<h1>{title}</h1>} subTitle={subTitle} content={description} extra={extra} breadcrumbRender={false}>{children}</PageContainer>;
}
