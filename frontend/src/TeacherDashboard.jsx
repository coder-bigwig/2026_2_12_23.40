
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { useNavigate } from 'react-router-dom';
import TeacherReview from './TeacherReview';
import TeacherUserManagement from './TeacherUserManagement';
import ResourceFileManagement from './ResourceFileManagement';
import TeacherAIModule from './TeacherAIModule';
import { persistJupyterTokenFromUrl } from './jupyterAuth';
import './TeacherDashboard.css';

const API_BASE_URL = process.env.REACT_APP_API_URL || '';
const JUPYTERHUB_URL = process.env.REACT_APP_JUPYTERHUB_URL || '';
const DEFAULT_JUPYTERHUB_URL = `${window.location.origin}/jupyter/hub/home`;
const DEFAULT_JUPYTERHUB_HEALTH_URL = `${window.location.origin}/jupyter/hub/health`;
const LEGACY_JUPYTERHUB_URL = `${window.location.protocol}//${window.location.hostname}:8003/jupyter/hub/home`;

const TABS = [
  { key: 'courses', label: '课程库', tip: '课程与实验管理', Icon: CourseTabIcon },
  { key: 'progress', label: '学生进度', tip: '查看完成情况', Icon: ProgressTabIcon },
  { key: 'review', label: '提交审阅', tip: '批改学生作业', Icon: ReviewTabIcon },
  { key: 'users', label: '用户管理', tip: '班级和学生', Icon: UserTabIcon },
  { key: 'resources', label: '资源文件', tip: '平台资源管理', Icon: ResourceTabIcon },
  { key: 'ai', label: 'AI功能', tip: '模型与密钥配置', Icon: AITabIcon },
];

function formatDate(v) {
  if (!v) return '-';
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return '-';
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function formatDateTime(v) {
  if (!v) return '-';
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return '-';
  return `${formatDate(v)} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function progressStatusKey(status) {
  const v = String(status || '').toLowerCase();
  if (v.includes('评分') || v.includes('graded')) return 'graded';
  if (v.includes('提交') || v.includes('submit')) return 'submitted';
  if (v.includes('进行') || v.includes('progress')) return 'in-progress';
  return 'not-started';
}

function isCompleted(status) {
  const key = progressStatusKey(status);
  return key === 'submitted' || key === 'graded';
}

function getErrorMessage(error, fallback) {
  if (error?.response?.status === 413) return '附件过大，请压缩后重试（当前限制 200MB）';
  return error?.response?.data?.detail || fallback;
}

function parseTags(v) {
  return String(v || '')
    .split(',')
    .map((x) => x.trim())
    .filter(Boolean);
}

function courseIconMeta(item) {
  const text = `${item?.name || ''} ${item?.title || ''} ${item?.description || ''} ${(item?.tags || []).join(' ')}`.toLowerCase();
  if (text.includes('vision') || text.includes('自动驾驶') || text.includes('视觉')) return { label: 'CV', cls: 'theme-vision' };
  if (text.includes('matplotlib') || text.includes('可视化') || text.includes('图表')) return { label: 'PLT', cls: 'theme-plot' };
  if (text.includes('pandas')) return { label: 'PD', cls: 'theme-pandas' };
  if (text.includes('numpy')) return { label: 'NP', cls: 'theme-numpy' };
  if (text.includes('machine learning') || text.includes('scikit') || text.includes('机器学习')) return { label: 'ML', cls: 'theme-ml' };
  if (text.includes('python')) return { label: 'PY', cls: 'theme-python' };
  return { label: 'LAB', cls: 'theme-generic' };
}

function resolveCourseName(item) {
  const explicit = String(item?.course_name || '').trim();
  if (explicit) return explicit;
  const path = String(item?.notebook_path || '').trim();
  const first = path.split('/').filter(Boolean)[0] || '';
  if (first && first.toLowerCase() !== 'course') return first;
  return 'Python程序设计';
}

function normalizeTeacherCourses(items) {
  if (!Array.isArray(items)) return [];
  const hasCourseShape = items.some((item) => Array.isArray(item?.experiments) || item?.name);

  if (hasCourseShape) {
    return items
      .map((item) => {
        const experiments = Array.isArray(item?.experiments)
          ? [...item.experiments].sort((a, b) => new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime())
          : [];
        return {
          id: item?.id,
          name: item?.name || '未命名课程',
          description: item?.description || '',
          created_by: item?.created_by || '',
          created_at: item?.created_at || null,
          updated_at: item?.updated_at || item?.latest_experiment_at || item?.created_at || null,
          experiment_count: Number(item?.experiment_count ?? experiments.length),
          published_count: Number(item?.published_count ?? experiments.filter((exp) => exp?.published).length),
          tags: Array.isArray(item?.tags) ? item.tags : [],
          experiments,
        };
      })
      .sort((a, b) => new Date(b.updated_at || b.created_at || 0).getTime() - new Date(a.updated_at || a.created_at || 0).getTime());
  }

  const grouped = new Map();
  items.forEach((exp) => {
    const name = resolveCourseName(exp);
    const key = name.toLowerCase();
    const cur = grouped.get(key) || {
      id: `legacy-${key}`,
      name,
      description: '',
      created_by: exp?.created_by || '',
      created_at: exp?.created_at || null,
      updated_at: exp?.created_at || null,
      experiment_count: 0,
      published_count: 0,
      tags: new Set(),
      experiments: [],
    };
    cur.experiments.push(exp);
    cur.experiment_count += 1;
    if (exp?.published) cur.published_count += 1;
    (exp?.tags || []).forEach((tag) => tag && cur.tags.add(tag));
    if ((exp?.created_at || '') > (cur.updated_at || '')) cur.updated_at = exp.created_at;
    grouped.set(key, cur);
  });

  return Array.from(grouped.values())
    .map((item) => ({
      ...item,
      tags: Array.from(item.tags),
      experiments: item.experiments.sort((a, b) => new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime()),
    }))
    .sort((a, b) => new Date(b.updated_at || 0).getTime() - new Date(a.updated_at || 0).getTime());
}

function flattenExperiments(courses) {
  const rows = [];
  (courses || []).forEach((course) => {
    (course?.experiments || []).forEach((exp) => rows.push(exp));
  });
  return rows;
}

function TeacherDashboard({ username }) {
  const navigate = useNavigate();
  const [activeTab, setActiveTab] = useState('courses');
  const [courses, setCourses] = useState([]);
  const [progress, setProgress] = useState([]);
  const [submissions, setSubmissions] = useState([]);
  const [loadingCourses, setLoadingCourses] = useState(false);
  const [loadingProgress, setLoadingProgress] = useState(false);
  const [loadingSubmissions, setLoadingSubmissions] = useState(false);

  const [showCourseEditor, setShowCourseEditor] = useState(false);
  const [editingCourse, setEditingCourse] = useState(null);
  const [showExperimentEditor, setShowExperimentEditor] = useState(false);
  const [editingExperiment, setEditingExperiment] = useState(null);
  const [targetCourse, setTargetCourse] = useState(null);

  const currentTab = TABS.find((item) => item.key === activeTab) || TABS[0];

  const loadCourses = useCallback(async () => {
    setLoadingCourses(true);
    try {
      const res = await axios.get(`${API_BASE_URL}/api/teacher/courses`, { params: { teacher_username: username } });
      setCourses(normalizeTeacherCourses(res.data));
    } catch (error) {
      console.error('loadCourses failed', error);
      alert(getErrorMessage(error, '加载课程库失败'));
      setCourses([]);
    } finally {
      setLoadingCourses(false);
    }
  }, [username]);

  const loadProgress = useCallback(async () => {
    setLoadingProgress(true);
    try {
      const res = await axios.get(`${API_BASE_URL}/api/teacher/progress`, { params: { teacher_username: username } });
      setProgress(Array.isArray(res.data) ? res.data : []);
    } catch (error) {
      console.error('loadProgress failed', error);
      alert(getErrorMessage(error, '加载学生进度失败'));
      setProgress([]);
    } finally {
      setLoadingProgress(false);
    }
  }, [username]);

  const loadSubmissions = useCallback(async () => {
    setLoadingSubmissions(true);
    try {
      const source = courses.length > 0
        ? courses
        : normalizeTeacherCourses((await axios.get(`${API_BASE_URL}/api/teacher/courses`, { params: { teacher_username: username } })).data || []);
      const experimentIds = source.flatMap((course) => (course?.experiments || []).map((exp) => exp.id)).filter(Boolean);
      if (experimentIds.length === 0) {
        setSubmissions([]);
        return;
      }

      const lists = await Promise.all(
        experimentIds.map((id) =>
          axios
            .get(`${API_BASE_URL}/api/teacher/experiments/${id}/submissions`)
            .then((res) => (Array.isArray(res.data) ? res.data : []))
            .catch(() => [])
        )
      );
      setSubmissions(lists.flat());
    } catch (error) {
      console.error('loadSubmissions failed', error);
      alert(getErrorMessage(error, '加载提交记录失败'));
      setSubmissions([]);
    } finally {
      setLoadingSubmissions(false);
    }
  }, [courses, username]);

  useEffect(() => {
    loadCourses();
    loadProgress();
  }, [loadCourses, loadProgress]);

  useEffect(() => {
    if (activeTab === 'review') loadSubmissions();
  }, [activeTab, loadSubmissions]);

  const handleGrade = async (submissionId, score, comment) => {
    try {
      await axios.post(`${API_BASE_URL}/api/teacher/grade/${submissionId}`, null, {
        params: { score, comment, teacher_username: username },
      });
      alert('评分成功');
      await loadSubmissions();
    } catch (error) {
      console.error('grade failed', error);
      alert(getErrorMessage(error, '评分失败'));
    }
  };

  const handleCreateCourse = async (formData) => {
    const payload = {
      name: String(formData.name || '').trim(),
      description: String(formData.description || '').trim(),
      teacher_username: username,
    };
    const res = await axios.post(`${API_BASE_URL}/api/teacher/courses`, payload);
    await loadCourses();
    return res.data;
  };

  const handleUpdateCourse = async (course, formData) => {
    const payload = {
      name: String(formData.name || '').trim(),
      description: String(formData.description || '').trim(),
      teacher_username: username,
    };
    const res = await axios.patch(`${API_BASE_URL}/api/teacher/courses/${course.id}`, payload);
    await loadCourses();
    return res.data;
  };

  const handleDeleteCourse = async (course) => {
    const total = Number(course?.experiment_count ?? course?.experiments?.length ?? 0);
    const hasExperiments = total > 0;
    const ok = hasExperiments
      ? window.confirm(`课程《${course?.name || '-'}》下有 ${total} 个实验，删除课程会一并删除实验。是否继续？`)
      : window.confirm(`确定删除课程《${course?.name || '-'}》吗？`);
    if (!ok) return;

    try {
      await axios.delete(`${API_BASE_URL}/api/teacher/courses/${course.id}`, {
        params: { teacher_username: username, delete_experiments: hasExperiments },
      });
      await loadCourses();
      alert('课程删除成功');
    } catch (error) {
      console.error('delete course failed', error);
      alert(getErrorMessage(error, '删除课程失败'));
    }
  };

  const handleToggleCoursePublish = async (course) => {
    const total = Number(course?.experiment_count ?? course?.experiments?.length ?? 0);
    if (total <= 0) {
      alert('课程下暂无实验，无法发布');
      return;
    }

    const currentPublished = Number(course?.published_count ?? 0) === total;
    try {
      await axios.patch(`${API_BASE_URL}/api/teacher/courses/${course.id}/publish`, null, {
        params: { teacher_username: username, published: !currentPublished },
      });
      await loadCourses();
      alert(currentPublished ? '已取消发布课程' : '课程已发布');
    } catch (error) {
      console.error('toggle course publish failed', error);
      alert(getErrorMessage(error, '课程发布操作失败'));
    }
  };

  const buildExperimentPayload = (experiment, formData, course) => ({
    ...experiment,
    title: formData.title,
    description: formData.description,
    difficulty: formData.difficulty,
    tags: parseTags(formData.tags),
    notebook_path: formData.notebook_path,
    published: Boolean(formData.published),
    course_id: course.id,
    course_name: course.name,
    created_by: experiment.created_by || username,
    created_at: experiment.created_at || new Date().toISOString(),
    resources: experiment.resources || { cpu: 1.0, memory: '2G', storage: '1G' },
  });

  const handleCreateExperiment = async (course, formData) => {
    const payload = {
      title: formData.title,
      description: formData.description,
      difficulty: formData.difficulty,
      tags: parseTags(formData.tags),
      notebook_path: formData.notebook_path,
      published: Boolean(formData.published),
      course_id: course.id,
      course_name: course.name,
      created_by: username,
    };
    const res = await axios.post(`${API_BASE_URL}/api/experiments`, payload);
    await loadCourses();
    return res.data;
  };

  const handleUpdateExperiment = async (course, experiment, formData) => {
    const payload = buildExperimentPayload(experiment, formData, course);
    const res = await axios.put(`${API_BASE_URL}/api/experiments/${experiment.id}`, payload);
    await loadCourses();
    return res.data;
  };

  const handleToggleExperimentPublish = async (course, experiment) => {
    try {
      const payload = buildExperimentPayload(
        experiment,
        {
          title: experiment.title || '',
          description: experiment.description || '',
          difficulty: experiment.difficulty || '初级',
          tags: Array.isArray(experiment.tags) ? experiment.tags.join(', ') : '',
          notebook_path: experiment.notebook_path || '',
          published: !experiment.published,
        },
        course
      );
      await axios.put(`${API_BASE_URL}/api/experiments/${experiment.id}`, payload);
      await loadCourses();
      alert(experiment.published ? '已取消发布实验' : '实验已发布');
    } catch (error) {
      console.error('toggle experiment publish failed', error);
      alert(getErrorMessage(error, '实验发布操作失败'));
    }
  };

  const handleDeleteExperiment = async (experiment) => {
    if (!window.confirm(`确定删除实验《${experiment?.title || experiment?.id || '-'}》吗？`)) return;
    try {
      await axios.delete(`${API_BASE_URL}/api/experiments/${experiment.id}`);
      await loadCourses();
      alert('实验删除成功');
    } catch (error) {
      console.error('delete experiment failed', error);
      alert(getErrorMessage(error, '删除实验失败'));
    }
  };

  const experiments = useMemo(() => flattenExperiments(courses), [courses]);
  const courseMap = useMemo(() => {
    const map = {};
    experiments.forEach((exp) => {
      map[exp.id] = exp;
    });
    return map;
  }, [experiments]);

  const courseCount = courses.length;
  const experimentCount = experiments.length;
  const publishedCount = useMemo(() => experiments.filter((item) => item.published).length, [experiments]);

  const logout = () => {
    localStorage.clear();
    window.location.reload();
  };

  const openJupyterHub = async () => {
    try {
      const resp = await axios.get(`${API_BASE_URL}/api/jupyterhub/auto-login-url`, { params: { username } });
      const autoLoginUrl = resp?.data?.jupyter_url;
      if (autoLoginUrl) {
        const launchUrl = persistJupyterTokenFromUrl(autoLoginUrl);
        window.open(launchUrl, '_blank', 'noopener,noreferrer');
        return;
      }
    } catch (err) {
      // fallback to below
    }

    if (JUPYTERHUB_URL) {
      window.open(JUPYTERHUB_URL, '_blank', 'noopener,noreferrer');
      return;
    }

    try {
      const resp = await fetch(DEFAULT_JUPYTERHUB_HEALTH_URL, { method: 'GET', credentials: 'omit' });
      if (resp.ok) {
        window.open(DEFAULT_JUPYTERHUB_URL, '_blank', 'noopener,noreferrer');
        return;
      }
    } catch (err) {
      // ignore
    }

    window.open(LEGACY_JUPYTERHUB_URL, '_blank', 'noopener,noreferrer');
  };

  return (
    <div className="teacher-lab-shell">
      <header className="teacher-lab-topbar">
        <div className="teacher-lab-brand">
          <h1>福州理工学院AI编程实践教学平台</h1>
          <p>教师管理端 · AI Programming Practice Teaching Platform</p>
        </div>
        <div className="teacher-lab-user">
          <span className="teacher-lab-avatar">{(username || 'T').slice(0, 1).toUpperCase()}</span>
          <div className="teacher-lab-user-text">
            <span className="teacher-lab-user-name">教师账号：{username}</span>
            <span className="teacher-lab-user-role">角色：教师管理员</span>
          </div>
          <button type="button" className="teacher-lab-jhub" onClick={openJupyterHub}>进入 JupyterHub</button>
          <button type="button" className="teacher-lab-logout" onClick={logout}>退出</button>
        </div>
      </header>

      <div className="teacher-lab-layout">
        <aside className="teacher-lab-sidebar">
          <div className="teacher-lab-sidebar-title">模块</div>
          {TABS.map((tab) => (
            <button
              key={tab.key}
              type="button"
              className={`teacher-lab-menu-item ${activeTab === tab.key ? 'active' : ''}`}
              onClick={() => setActiveTab(tab.key)}
            >
              <span className="teacher-lab-menu-icon"><tab.Icon /></span>
              <span className="teacher-lab-menu-text"><strong>{tab.label}</strong><small>{tab.tip}</small></span>
            </button>
          ))}
        </aside>

        <section className="teacher-lab-content">
          <div className="teacher-lab-breadcrumb">教师端 / <strong>{currentTab.label}</strong></div>

          {activeTab === 'courses' ? (
            <>
              <div className="teacher-lab-toolbar">
                <div className="teacher-lab-toolbar-stats">
                  <span>课程总数：{courseCount}</span>
                  <span>实验总数：{experimentCount}</span>
                  <span>已发布实验：{publishedCount}</span>
                </div>
                <button type="button" className="teacher-lab-create-btn" onClick={() => {
                  setEditingCourse(null);
                  setShowCourseEditor(true);
                }}>
                  + 创建课程
                </button>
              </div>

              <CoursePanel
                courses={courses}
                loading={loadingCourses}
                onCreateExperiment={(course) => {
                  setTargetCourse(course);
                  setEditingExperiment(null);
                  setShowExperimentEditor(true);
                }}
                onEditCourse={(course) => {
                  setEditingCourse(course);
                  setShowCourseEditor(true);
                }}
                onPublishCourse={handleToggleCoursePublish}
                onDeleteCourse={handleDeleteCourse}
                onOpenExperiment={(experiment) => navigate(`/workspace/${experiment.id}`)}
                onEditExperiment={(course, experiment) => {
                  setTargetCourse(course);
                  setEditingExperiment(experiment);
                  setShowExperimentEditor(true);
                }}
                onPublishExperiment={handleToggleExperimentPublish}
                onDeleteExperiment={handleDeleteExperiment}
              />
            </>
          ) : null}

          {activeTab === 'progress' ? <ProgressPanel progress={progress} loading={loadingProgress} courseMap={courseMap} /> : null}

          {activeTab === 'review' ? (
            <div className="teacher-lab-section">
              <TeacherReview username={username} submissions={submissions} loading={loadingSubmissions} onGrade={handleGrade} />
            </div>
          ) : null}

          {activeTab === 'users' ? (
            <div className="teacher-lab-section">
              <TeacherUserManagement username={username} />
            </div>
          ) : null}

          {activeTab === 'resources' ? (
            <div className="teacher-lab-section">
              <ResourceFileManagement username={username} />
            </div>
          ) : null}

          {activeTab === 'ai' ? (
            <div className="teacher-lab-section">
              <TeacherAIModule username={username} />
            </div>
          ) : null}
        </section>
      </div>

      {showCourseEditor ? (
        <CourseEditorModal
          initialCourse={editingCourse}
          onClose={() => {
            setShowCourseEditor(false);
            setEditingCourse(null);
          }}
          onCreate={handleCreateCourse}
          onUpdate={handleUpdateCourse}
        />
      ) : null}

      {showExperimentEditor && targetCourse ? (
        <ExperimentEditorModal
          course={targetCourse}
          initialExperiment={editingExperiment}
          onClose={() => {
            setShowExperimentEditor(false);
            setEditingExperiment(null);
            setTargetCourse(null);
          }}
          onCreate={handleCreateExperiment}
          onUpdate={handleUpdateExperiment}
        />
      ) : null}
    </div>
  );
}

function CoursePanel({
  courses,
  loading,
  onCreateExperiment,
  onEditCourse,
  onPublishCourse,
  onDeleteCourse,
  onOpenExperiment,
  onEditExperiment,
  onPublishExperiment,
  onDeleteExperiment,
}) {
  const [expandedCourses, setExpandedCourses] = useState({});
  const toggleExpanded = (courseId) => setExpandedCourses((prev) => ({ ...prev, [courseId]: !prev[courseId] }));

  if (loading) return <div className="teacher-lab-loading">正在加载课程库...</div>;

  return (
    <div className="teacher-lab-course-section">
      {courses.length === 0 ? (
        <div className="teacher-lab-empty">当前暂无课程，请先创建课程。</div>
      ) : (
        <div className="teacher-lab-card-grid">
          {courses.map((course) => {
            const experiments = Array.isArray(course.experiments) ? course.experiments : [];
            const firstExperiment = experiments[0] || {};
            const icon = courseIconMeta({
              name: course.name,
              title: firstExperiment.title,
              description: course.description || firstExperiment.description,
              tags: course.tags?.length ? course.tags : firstExperiment.tags,
            });

            const totalExperiments = Number(course.experiment_count ?? experiments.length);
            const publishedCount = Number(course.published_count ?? experiments.filter((item) => item.published).length);
            const allPublished = totalExperiments > 0 && publishedCount === totalExperiments;
            const expanded = Boolean(expandedCourses[course.id]);

            return (
              <article className="teacher-lab-card" key={course.id}>
                <div className={`teacher-lab-logo ${icon.cls}`}><span>{icon.label}</span></div>
                <h3>{course.name || '未命名课程'}</h3>
                <div className="teacher-lab-card-headline">
                  <span className={`teacher-lab-status ${allPublished ? 'published' : 'draft'}`}>
                    {allPublished ? '课程已发布' : `已发布 ${publishedCount}/${totalExperiments}`}
                  </span>
                  <span className="teacher-lab-difficulty">实验数：{totalExperiments}</span>
                </div>
                <p className="teacher-lab-desc">
                  {course.description || firstExperiment.description || `本课程包含 ${totalExperiments} 个实验，点击下方按钮查看实验列表。`}
                </p>
                <div className="teacher-lab-chip-row">
                  {(course.tags?.length ? course.tags : ['无标签']).map((tag) => (
                    <span key={`${course.id}-${tag}`} className="teacher-lab-chip">{tag}</span>
                  ))}
                </div>
                <div className="teacher-lab-meta-row">创建者：{course.created_by || '未知'}</div>
                <div className="teacher-lab-meta-row">最近更新时间：{formatDate(course.updated_at || course.created_at)}</div>

                <div className="teacher-lab-card-actions">
                  <button type="button" className="teacher-lab-btn primary" onClick={() => toggleExpanded(course.id)}>
                    {expanded ? '收起实验' : '查看实验'}
                  </button>
                  <button type="button" className="teacher-lab-btn" onClick={() => onCreateExperiment(course)}>+ 添加实验</button>
                  <button type="button" className="teacher-lab-btn" onClick={() => onEditCourse(course)}>编辑课程</button>
                </div>

                <div className="teacher-lab-card-actions">
                  <button type="button" className="teacher-lab-btn highlight" onClick={() => onPublishCourse(course)}>
                    {allPublished ? '取消发布课程' : '发布课程'}
                  </button>
                  <button type="button" className="teacher-lab-btn danger" onClick={() => onDeleteCourse(course)}>删除课程</button>
                </div>

                {expanded ? (
                  <div className="teacher-lab-experiment-list">
                    {experiments.length === 0 ? (
                      <div className="teacher-lab-experiment-item">
                        <div className="teacher-lab-experiment-meta">当前课程暂无实验，请点击“添加实验”。</div>
                      </div>
                    ) : (
                      experiments.map((experiment) => (
                        <div key={experiment.id} className="teacher-lab-experiment-item">
                          <div className="teacher-lab-experiment-main">
                            <strong>{experiment.title || '未命名实验'}</strong>
                            <span className={`teacher-lab-status ${experiment.published ? 'published' : 'draft'}`}>
                              {experiment.published ? '已发布' : '草稿'}
                            </span>
                          </div>
                          <div className="teacher-lab-experiment-meta">
                            难度：{experiment.difficulty || '-'} · Notebook：{experiment.notebook_path || '未配置'}
                          </div>
                          <div className="teacher-lab-card-actions teacher-lab-experiment-actions">
                            <button type="button" className="teacher-lab-btn primary" onClick={() => onOpenExperiment(experiment)}>打开</button>
                            <button type="button" className="teacher-lab-btn" onClick={() => onEditExperiment(course, experiment)}>编辑</button>
                            <button type="button" className="teacher-lab-btn highlight" onClick={() => onPublishExperiment(course, experiment)}>
                              {experiment.published ? '取消发布' : '发布'}
                            </button>
                            <button type="button" className="teacher-lab-btn danger" onClick={() => onDeleteExperiment(experiment)}>删除</button>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                ) : null}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

function ProgressPanel({ progress, loading, courseMap }) {
  const [filter, setFilter] = useState('all');
  const total = progress.length;
  const completed = useMemo(() => progress.filter((item) => isCompleted(item.status)).length, [progress]);
  const pending = total - completed;
  const rate = total > 0 ? ((completed / total) * 100).toFixed(1) : '0.0';

  const rows = useMemo(() => {
    if (filter === 'completed') return progress.filter((item) => isCompleted(item.status));
    if (filter === 'incomplete') return progress.filter((item) => !isCompleted(item.status));
    return progress;
  }, [filter, progress]);

  const statusLabel = {
    'not-started': '未开始',
    'in-progress': '进行中',
    submitted: '已提交',
    graded: '已评分',
  };

  if (loading) return <div className="teacher-lab-loading">正在加载学生进度...</div>;

  return (
    <div className="teacher-lab-section teacher-lab-progress">
      <div className="teacher-lab-progress-stats">
        <div className="teacher-lab-progress-stat"><span>总记录</span><strong>{total}</strong></div>
        <div className="teacher-lab-progress-stat success"><span>已完成</span><strong>{completed}</strong></div>
        <div className="teacher-lab-progress-stat warning"><span>未完成</span><strong>{pending}</strong></div>
        <div className="teacher-lab-progress-stat info"><span>完成率</span><strong>{rate}%</strong></div>
      </div>

      <div className="teacher-lab-filter-row">
        <label htmlFor="teacher-progress-filter">状态筛选：</label>
        <select id="teacher-progress-filter" value={filter} onChange={(event) => setFilter(event.target.value)}>
          <option value="all">全部</option>
          <option value="completed">已完成</option>
          <option value="incomplete">未完成</option>
        </select>
      </div>

      <div className="teacher-lab-table-wrap">
        <table className="teacher-lab-table">
          <thead>
            <tr>
              <th>学号</th>
              <th>实验</th>
              <th>状态</th>
              <th>开始时间</th>
              <th>提交时间</th>
              <th>分数</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan="6" className="teacher-lab-empty-row">当前筛选条件下暂无数据</td>
              </tr>
            ) : (
              rows.map((item, index) => {
                const key = progressStatusKey(item.status);
                return (
                  <tr key={`${item.student_id}-${item.experiment_id}-${index}`}>
                    <td>{item.student_id || '-'}</td>
                    <td>{courseMap[item.experiment_id]?.title || item.experiment_id || '-'}</td>
                    <td><span className={`teacher-lab-progress-badge ${key}`}>{statusLabel[key] || item.status || '-'}</span></td>
                    <td>{formatDateTime(item.start_time)}</td>
                    <td>{formatDateTime(item.submit_time)}</td>
                    <td>{item.score === null || item.score === undefined ? '-' : item.score}</td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function CourseEditorModal({ initialCourse, onClose, onCreate, onUpdate }) {
  const isEdit = Boolean(initialCourse);
  const [formData, setFormData] = useState(() => ({
    name: initialCourse?.name || '',
    description: initialCourse?.description || '',
  }));
  const [saving, setSaving] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      if (isEdit) {
        await onUpdate(initialCourse, formData);
        alert('课程更新成功');
      } else {
        await onCreate(formData);
        alert('课程创建成功');
      }
      onClose();
    } catch (error) {
      console.error('save course failed', error);
      alert(getErrorMessage(error, isEdit ? '更新课程失败' : '创建课程失败'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(event) => event.stopPropagation()}>
        <h2>{isEdit ? '编辑课程' : '创建课程'}</h2>
        <form onSubmit={submit}>
          <div className="form-group">
            <label htmlFor="course-name">课程名称</label>
            <input
              id="course-name"
              type="text"
              value={formData.name}
              onChange={(e) => setFormData({ ...formData, name: e.target.value })}
              placeholder="例如：Python程序设计"
              required
            />
          </div>
          <div className="form-group">
            <label htmlFor="course-description">课程简介（可选）</label>
            <textarea
              id="course-description"
              value={formData.description}
              onChange={(e) => setFormData({ ...formData, description: e.target.value })}
              placeholder="请输入课程简介"
            />
          </div>
          <div className="form-actions">
            <button type="button" onClick={onClose} disabled={saving}>取消</button>
            <button type="submit" disabled={saving}>{saving ? '处理中...' : (isEdit ? '保存修改' : '创建课程')}</button>
          </div>
        </form>
      </div>
    </div>
  );
}

function ExperimentEditorModal({ course, initialExperiment, onClose, onCreate, onUpdate }) {
  const isEdit = Boolean(initialExperiment);
  const [formData, setFormData] = useState(() => ({
    title: initialExperiment?.title || '',
    description: initialExperiment?.description || '',
    difficulty: initialExperiment?.difficulty || '初级',
    tags: Array.isArray(initialExperiment?.tags) ? initialExperiment.tags.join(', ') : '',
    notebook_path: initialExperiment?.notebook_path || '',
    published: Boolean(initialExperiment?.published),
  }));
  const [files, setFiles] = useState([]);
  const [saving, setSaving] = useState(false);

  const onFileChange = (event) => {
    const next = Array.from(event.target.files || []);
    setFiles((prev) => {
      const keys = new Set(prev.map((file) => `${file.name}-${file.size}`));
      return [...prev, ...next.filter((file) => !keys.has(`${file.name}-${file.size}`))];
    });
    event.target.value = '';
  };

  const removeFile = (idx) => setFiles((prev) => prev.filter((_, i) => i !== idx));

  const submit = async (event) => {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      const experiment = isEdit
        ? await onUpdate(course, initialExperiment, formData)
        : await onCreate(course, formData);

      let uploadError = null;
      if (experiment?.id && files.length > 0) {
        try {
          const data = new FormData();
          files.forEach((file) => data.append('files', file));
          await axios.post(`${API_BASE_URL}/api/teacher/experiments/${experiment.id}/attachments`, data, {
            headers: { 'Content-Type': 'multipart/form-data' },
          });
        } catch (error) {
          uploadError = error;
        }
      }

      if (uploadError) {
        alert(`实验已保存，但附件上传失败：${getErrorMessage(uploadError, '请稍后重试')}`);
        onClose();
        return;
      }

      alert(isEdit ? '实验更新成功' : '实验创建成功');
      onClose();
    } catch (error) {
      console.error('save experiment failed', error);
      alert(getErrorMessage(error, isEdit ? '更新实验失败' : '创建实验失败'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(event) => event.stopPropagation()}>
        <h2>{isEdit ? '编辑实验' : `添加实验 · ${course?.name || ''}`}</h2>
        <form onSubmit={submit}>
          <div className="form-group">
            <label htmlFor="experiment-course-name">所属课程</label>
            <input id="experiment-course-name" type="text" value={course?.name || ''} disabled />
          </div>
          <div className="form-group">
            <label htmlFor="experiment-title">实验名称</label>
            <input id="experiment-title" type="text" value={formData.title} onChange={(e) => setFormData({ ...formData, title: e.target.value })} required />
          </div>
          <div className="form-group">
            <label htmlFor="experiment-description">实验描述</label>
            <textarea id="experiment-description" value={formData.description} onChange={(e) => setFormData({ ...formData, description: e.target.value })} placeholder="请输入实验目标、内容和说明" />
          </div>
          <div className="form-group">
            <label htmlFor="experiment-difficulty">难度</label>
            <select id="experiment-difficulty" value={formData.difficulty} onChange={(e) => setFormData({ ...formData, difficulty: e.target.value })}>
              <option value="初级">初级</option>
              <option value="中级">中级</option>
              <option value="高级">高级</option>
            </select>
          </div>
          <div className="form-group">
            <label htmlFor="experiment-tags">标签（逗号分隔）</label>
            <input id="experiment-tags" type="text" value={formData.tags} onChange={(e) => setFormData({ ...formData, tags: e.target.value })} placeholder="Python, 数据分析, 机器学习" />
          </div>
          <div className="form-group">
            <label htmlFor="experiment-notebook">Notebook 路径</label>
            <input id="experiment-notebook" type="text" value={formData.notebook_path} onChange={(e) => setFormData({ ...formData, notebook_path: e.target.value })} placeholder="course/example.ipynb" />
          </div>
          <div className="form-group">
            <label htmlFor="experiment-attachments">附件上传（可选，可多选）</label>
            <input id="experiment-attachments" type="file" multiple onChange={onFileChange} />
            {files.length > 0 ? (
              <ul className="teacher-lab-upload-list">
                {files.map((file, index) => (
                  <li key={`${file.name}-${file.size}`}>
                    <span>{file.name}</span>
                    <button type="button" onClick={() => removeFile(index)}>移除</button>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
          <div className="form-group checkbox">
            <label htmlFor="experiment-published">
              <input id="experiment-published" type="checkbox" checked={formData.published} onChange={(e) => setFormData({ ...formData, published: e.target.checked })} />
              保存后立即发布
            </label>
          </div>
          <div className="form-actions">
            <button type="button" onClick={onClose} disabled={saving}>取消</button>
            <button type="submit" disabled={saving}>{saving ? '处理中...' : (isEdit ? '保存修改' : '创建实验')}</button>
          </div>
        </form>
      </div>
    </div>
  );
}

function CourseTabIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3.5" y="4" width="17" height="16" rx="2.5" />
      <path d="M8 9h8M8 13h8M8 17h5" />
    </svg>
  );
}

function ProgressTabIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 18V8m6 10V5m6 13v-6m6 6V3" />
    </svg>
  );
}

function ReviewTabIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 5h16v14H4z" />
      <path d="M8 9h8M8 13h5" />
      <path d="m14 16 2 2 4-4" />
    </svg>
  );
}

function UserTabIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="9" cy="8" r="3" />
      <path d="M3.5 19c0-3 2.5-5 5.5-5s5.5 2 5.5 5" />
      <path d="M17 10h4M19 8v4" />
    </svg>
  );
}

function ResourceTabIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M6 4h12l2 3v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z" />
      <path d="M8 12h8M8 16h8M8 8h5" />
    </svg>
  );
}

function AITabIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 3v4M6.5 5.5l2.8 2.8M3 12h4M17 12h4M6.5 18.5l2.8-2.8M14.7 15.7l2.8 2.8" />
      <circle cx="12" cy="12" r="5" />
      <path d="M10.5 12.2l1 1 2-2.3" />
    </svg>
  );
}

export default TeacherDashboard;
