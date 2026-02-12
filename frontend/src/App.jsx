// App.jsx - 简化登录入口 + 角色路由
import React, { useState } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import axios from 'axios';
import TeacherDashboard from './TeacherDashboard';
import StudentCourseList from './StudentCourseList';
import ExperimentWorkspace from './ExperimentWorkspace';
import FloatingAIAssistant from './FloatingAIAssistant';
import './App.css';

// In production (served behind `training-nginx` on :8080), prefer same-origin `/api/*`.
// In dev mode, `start-dev.bat` sets `REACT_APP_API_URL=http://localhost:8001`.
const API_BASE_URL = process.env.REACT_APP_API_URL || '';

function App() {
    // Initialize from localStorage if available
    const [username, setUsername] = useState(() => localStorage.getItem('username') || '');
    const [password, setPassword] = useState('');
    const [rememberMe, setRememberMe] = useState(false);
    const [isLoading, setIsLoading] = useState(false);
    const [isLoggedIn, setIsLoggedIn] = useState(() => !!localStorage.getItem('isLoggedIn'));
    const [userRole, setUserRole] = useState(() => localStorage.getItem('userRole') || null);

    const handleLogin = async (e) => {
        e.preventDefault();

        if (!username.trim()) {
            alert('请输入用户名');
            return;
        }

        setIsLoading(true);

        try {
            const loginRes = await axios.post(`${API_BASE_URL}/api/auth/login`, {
                username: username.trim(),
                password
            });

            // Save to localStorage for persistence across refresh
            localStorage.setItem('username', loginRes.data.username);
            localStorage.setItem('userRole', loginRes.data.role);
            localStorage.setItem('isLoggedIn', 'true');
            if (loginRes.data.real_name) {
                localStorage.setItem('real_name', loginRes.data.real_name);
            } else {
                localStorage.removeItem('real_name');
            }
            if (loginRes.data.class_name) {
                localStorage.setItem('class_name', loginRes.data.class_name);
            } else {
                localStorage.removeItem('class_name');
            }
            if (loginRes.data.student_id) {
                localStorage.setItem('student_id', loginRes.data.student_id);
            } else {
                localStorage.removeItem('student_id');
            }
            if (loginRes.data.organization) {
                localStorage.setItem('organization', loginRes.data.organization);
            } else {
                localStorage.removeItem('organization');
            }

            setUsername(loginRes.data.username);
            setUserRole(loginRes.data.role);
            setIsLoggedIn(true);
        } catch (error) {
            console.error('登录失败:', error);
            alert(error.response?.data?.detail || '登录失败，请重试');
        } finally {
            setIsLoading(false);
        }
    };

    // 已登录：根据角色渲染不同界面
    return (
        <BrowserRouter>
            <Routes>
                <Route path="/login" element={
                    !isLoggedIn ? (
                        <LoginView
                            username={username}
                            setUsername={setUsername}
                            password={password}
                            setPassword={setPassword}
                            rememberMe={rememberMe}
                            setRememberMe={setRememberMe}
                            handleLogin={handleLogin}
                            isLoading={isLoading}
                        />
                    ) : (
                        <Navigate to="/" replace />
                    )
                } />
                <Route path="/workspace/:experimentId" element={
                    isLoggedIn ? <ExperimentWorkspace /> : <Navigate to="/login" replace />
                } />
                <Route path="/" element={
                    isLoggedIn ? (
                        userRole === 'teacher' ? (
                            <TeacherDashboard username={username} />
                        ) : (
                            <StudentCourseList username={username} />
                        )
                    ) : (
                        <Navigate to="/login" replace />
                    )
                } />
            </Routes>
            {isLoggedIn && <FloatingAIAssistant />}
        </BrowserRouter>
    );
}

function LoginView({ username, setUsername, password, setPassword, rememberMe, setRememberMe, handleLogin, isLoading }) {
    return (
        <div className="simple-login-container">
            <div className="simple-login-card">
                <div className="simple-login-header">
                    <h1>福州理工学院AI编程实践教学平台</h1>
                </div>

                <form onSubmit={handleLogin} className="simple-login-form">
                    <div className="simple-form-group">
                        <label>👤 账号</label>
                        <input
                            type="text"
                            value={username}
                            onChange={(e) => setUsername(e.target.value)}
                            placeholder="请输入账号"
                            disabled={isLoading}
                        />
                    </div>

                    <div className="simple-form-group">
                        <label>🔒 密码</label>
                        <input
                            type="password"
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                            placeholder="请输入密码"
                            disabled={isLoading}
                        />
                    </div>

                    <div className="simple-form-remember">
                        <label>
                            <input
                                type="checkbox"
                                checked={rememberMe}
                                onChange={(e) => setRememberMe(e.target.checked)}
                                disabled={isLoading}
                            />
                            <span>记住密码</span>
                        </label>
                    </div>

                    <button
                        type="submit"
                        className="simple-login-btn"
                        disabled={isLoading}
                    >
                        {isLoading ? '登录中...' : '登录'}
                    </button>
                </form>

                <div className="simple-login-footer">
                    <p>手机上使用RDP扫描左侧二维码或自动在电脑中启动：</p>
                    <div className="simple-footer-links">
                        <p className="simple-footer-link-item">1. 支持上网IP账户自动在电脑启动时打印！</p>
                        <p className="simple-footer-link-item">2. 在登录时RDP密钥将也并列到电脑桌面启动类型!</p>
                        <p className="simple-footer-link-item">3. 遇到无法连接情况可关闭此网页后重启!</p>
                    </div>
                </div>
            </div>
        </div>
    );
}

export default App;
