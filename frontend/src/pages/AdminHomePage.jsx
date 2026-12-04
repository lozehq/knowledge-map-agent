import { useNavigate } from 'react-router-dom';
import AdminNav from '../components/AdminNav.jsx';
import Icon from '../components/Icon.jsx';

const CARDS = [
  {
    to: '/admin/users',
    icon: 'users',
    title: '用户管理',
    desc: '创建账号、调整角色、启用或禁用用户。',
    meta: 'Admin only',
  },
  {
    to: '/admin/usage',
    icon: 'pie-chart',
    title: '用量看板',
    desc: '查看用户聊天、任务、tokens 和工具调用统计。',
    meta: 'Usage audit',
  },
  {
    to: '/admin/sources',
    icon: 'plug-zap',
    title: '源探测',
    desc: '检查上游模型源配置、列表拉取和可用性测试。',
    meta: 'Ops probe',
  },
];

export default function AdminHomePage() {
  const navigate = useNavigate();

  return (
    <div className="page">
      <div className="page-shell">
        <AdminNav
          title="管理员后台"
          subtitle="统一管理入口。主导航只保留一个后台入口，具体功能在这里进入。"
        />

        <div className="admin-home-grid">
          {CARDS.map((card) => (
            <button
              key={card.to}
              type="button"
              className="admin-home-card"
              onClick={() => navigate(card.to)}
            >
              <span className="admin-home-icon"><Icon name={card.icon} size={20} /></span>
              <span className="admin-home-body">
                <span className="admin-home-title">{card.title}</span>
                <span className="admin-home-desc">{card.desc}</span>
                <span className="admin-home-meta">{card.meta}</span>
              </span>
              <Icon name="arrow-right" size={16} />
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
