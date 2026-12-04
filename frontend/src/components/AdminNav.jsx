import { useLocation, useNavigate } from 'react-router-dom';
import Icon from './Icon.jsx';

const ADMIN_ITEMS = [
  { to: '/admin', icon: 'shield-check', label: '后台首页', desc: '统一入口' },
  { to: '/admin/users', icon: 'users', label: '用户管理', desc: '账号与权限' },
  { to: '/admin/usage', icon: 'pie-chart', label: '用量看板', desc: '消耗与任务' },
  { to: '/admin/sources', icon: 'plug-zap', label: '源探测', desc: '模型源运维' },
];

export default function AdminNav({ title, subtitle }) {
  const navigate = useNavigate();
  const location = useLocation();
  const isActive = (to) => {
    if (to === '/admin') return location.pathname === '/admin';
    return location.pathname === to || location.pathname.startsWith(`${to}/`);
  };

  return (
    <div className="admin-nav">
      {(title || subtitle) && (
        <div className="admin-nav-head">
          {title && <h1 className="page-title">{title}</h1>}
          {subtitle && <p className="page-subtitle">{subtitle}</p>}
        </div>
      )}
      <div className="admin-nav-tabs">
        {ADMIN_ITEMS.map((item) => (
          <button
            key={item.to}
            type="button"
            className={`admin-nav-tab ${isActive(item.to) ? 'active' : ''}`}
            onClick={() => navigate(item.to)}
          >
            <Icon name={item.icon} size={16} />
            <span>
              <strong>{item.label}</strong>
              <small>{item.desc}</small>
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
