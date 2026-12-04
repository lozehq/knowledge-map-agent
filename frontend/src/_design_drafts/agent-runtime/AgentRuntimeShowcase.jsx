/*
 * AgentRuntimeShowcase — 三套设计稿切换预览
 *
 * 访问：HashRouter 下 #/__designs/agent-runtime
 * 这是 dev 设计稿入口，不要求登录（公开路由）。
 */
import { useState } from 'react';
import NeuralGraphCanvas from './NeuralGraphCanvas.jsx';
import AgentFlowCockpit from './AgentFlowCockpit.jsx';
import CopilotRunway from './CopilotRunway.jsx';
import './showcase.css';

const PLANS = [
  {
    id: 'A',
    name: 'Neural Graph Canvas',
    tagline: '神经图谱画布 · 关系生成',
    note: '把任务运行表现成正在生长的语义网络：节点、连线、推理焦点和工具轨道同时流动。',
    Component: NeuralGraphCanvas,
  },
  {
    id: 'B',
    name: 'Agent Flow Cockpit',
    tagline: '流式驾驶舱 · 模型/工具管线',
    note: '用光束和数据令牌表达模型推理、工具调用和产物生成的连续管线，不再是静态后台卡片。',
    Component: AgentFlowCockpit,
  },
  {
    id: 'C',
    name: 'Copilot Runway',
    tagline: '执行跑道 · 对话到产物',
    note: '把 Agent 运行做成一条可跟随的跑道：用户意图、AI 对话、阶段跃迁和结果预览同步出现。',
    Component: CopilotRunway,
  },
];

export default function AgentRuntimeShowcase() {
  const [activeId, setActiveId] = useState('A');
  const active = PLANS.find(p => p.id === activeId) || PLANS[0];
  const Plan = active.Component;

  return (
    <div className="showcase-root" data-theme="light" data-accent="indigo">
      <header className="showcase-bar">
        <div className="showcase-bar-left">
          <span className="showcase-kicker">设计稿</span>
          <h1 className="showcase-h">Agent 任务运行 UI</h1>
          <span className="showcase-sub">三套方向 · 同一份运行数据</span>
        </div>
        <nav className="showcase-tabs">
          {PLANS.map((p) => (
            <button
              key={p.id}
              className={`showcase-tab ${activeId === p.id ? 'is-on' : ''}`}
              onClick={() => setActiveId(p.id)}
            >
              <span className="showcase-tab-id">{p.id}</span>
              <span className="showcase-tab-name">{p.name}</span>
              <span className="showcase-tab-line">{p.tagline}</span>
            </button>
          ))}
        </nav>
      </header>
      <div className="showcase-note">
        <strong>{active.name}</strong> · {active.note}
      </div>
      <div className="showcase-stage" key={activeId}>
        <Plan />
      </div>
    </div>
  );
}
