import React, { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import './TeacherUserManagement.css';

const API_BASE_URL = process.env.REACT_APP_API_URL || '';

function TeacherUserManagement({ username }) {
    const [classes, setClasses] = useState([]);
    const [students, setStudents] = useState([]);
    const [admissionYearOptions, setAdmissionYearOptions] = useState([]);
    const [keyword, setKeyword] = useState('');
    const [classFilter, setClassFilter] = useState('');
    const [admissionYearFilter, setAdmissionYearFilter] = useState('');
    const [page, setPage] = useState(1);
    const [pageSize] = useState(20);
    const [total, setTotal] = useState(0);
    const [loading, setLoading] = useState(false);

    const [showClassModal, setShowClassModal] = useState(false);
    const [newClassName, setNewClassName] = useState('');
    const [selectedClassFile, setSelectedClassFile] = useState(null);
    const [classImportResult, setClassImportResult] = useState(null);

    const [showImportModal, setShowImportModal] = useState(false);
    const [selectedFile, setSelectedFile] = useState(null);
    const [importResult, setImportResult] = useState(null);

    const totalPages = useMemo(() => Math.max(1, Math.ceil(total / pageSize)), [total, pageSize]);

    const loadClasses = useCallback(async () => {
        try {
            const res = await axios.get(`${API_BASE_URL}/api/admin/classes`, {
                params: { teacher_username: username }
            });
            setClasses(res.data || []);
        } catch (error) {
            console.error('加载班级失败:', error);
            alert(error.response?.data?.detail || '加载班级失败');
        }
    }, [username]);

    const loadAdmissionYears = useCallback(async () => {
        try {
            const res = await axios.get(`${API_BASE_URL}/api/admin/students/admission-years`, {
                params: { teacher_username: username }
            });
            setAdmissionYearOptions(res.data || []);
        } catch (error) {
            console.error('加载入学年级失败:', error);
            setAdmissionYearOptions([]);
        }
    }, [username]);

    const loadStudents = useCallback(async ({
        targetPage = 1,
        targetKeyword = '',
        targetClass = '',
        targetAdmissionYear = ''
    } = {}) => {
        setLoading(true);
        try {
            const res = await axios.get(`${API_BASE_URL}/api/admin/students`, {
                params: {
                    teacher_username: username,
                    keyword: targetKeyword,
                    class_name: targetClass,
                    admission_year: targetAdmissionYear,
                    page: targetPage,
                    page_size: pageSize
                }
            });
            setStudents(res.data.items || []);
            setTotal(res.data.total || 0);
            setPage(res.data.page || targetPage);
        } catch (error) {
            console.error('加载学生失败:', error);
            alert(error.response?.data?.detail || '加载学生失败');
        } finally {
            setLoading(false);
        }
    }, [pageSize, username]);

    useEffect(() => {
        loadClasses();
        loadAdmissionYears();
        loadStudents();
    }, [loadAdmissionYears, loadClasses, loadStudents]);

    const handleSearch = () => {
        loadStudents({
            targetPage: 1,
            targetKeyword: keyword,
            targetClass: classFilter,
            targetAdmissionYear: admissionYearFilter
        });
    };

    const handleResetSearch = () => {
        setKeyword('');
        setClassFilter('');
        setAdmissionYearFilter('');
        loadStudents();
    };

    const handleDownloadTemplate = async (format) => {
        try {
            const res = await axios.get(`${API_BASE_URL}/api/admin/students/template`, {
                params: {
                    teacher_username: username,
                    format
                },
                responseType: 'blob'
            });

            const blob = new Blob([res.data]);
            const url = window.URL.createObjectURL(blob);
            const anchor = document.createElement('a');
            anchor.href = url;
            anchor.download = `student_import_template.${format}`;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            window.URL.revokeObjectURL(url);
        } catch (error) {
            console.error('下载模板失败:', error);
            alert(error.response?.data?.detail || '下载模板失败');
        }
    };

    const handleDownloadClassTemplate = async (format) => {
        try {
            const res = await axios.get(`${API_BASE_URL}/api/admin/classes/template`, {
                params: {
                    teacher_username: username,
                    format
                },
                responseType: 'blob'
            });

            const blob = new Blob([res.data]);
            const url = window.URL.createObjectURL(blob);
            const anchor = document.createElement('a');
            anchor.href = url;
            anchor.download = `class_import_template.${format}`;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            window.URL.revokeObjectURL(url);
        } catch (error) {
            console.error('下载班级模板失败:', error);
            alert(error.response?.data?.detail || '下载班级模板失败');
        }
    };

    const handleOpenClassModal = () => {
        setSelectedClassFile(null);
        setClassImportResult(null);
        setShowClassModal(true);
    };

    const handleCreateClass = async () => {
        const name = newClassName.trim();
        if (!name) {
            alert('请输入班级名称');
            return;
        }

        try {
            await axios.post(`${API_BASE_URL}/api/admin/classes`, {
                name,
                teacher_username: username
            });
            setNewClassName('');
            await loadClasses();
            alert('班级创建成功');
        } catch (error) {
            console.error('创建班级失败:', error);
            alert(error.response?.data?.detail || '创建班级失败');
        }
    };

    const handleDeleteClass = async (classId, className) => {
        if (!window.confirm(`确定删除班级 ${className} 吗？`)) {
            return;
        }

        try {
            await axios.delete(`${API_BASE_URL}/api/admin/classes/${classId}`, {
                params: { teacher_username: username }
            });
            await loadClasses();
            alert('班级删除成功');
        } catch (error) {
            console.error('删除班级失败:', error);
            alert(error.response?.data?.detail || '删除班级失败');
        }
    };

    const handleImportClasses = async () => {
        if (!selectedClassFile) {
            alert('请选择班级导入文件');
            return;
        }

        const formData = new FormData();
        formData.append('file', selectedClassFile);

        try {
            const res = await axios.post(`${API_BASE_URL}/api/admin/classes/import`, formData, {
                params: { teacher_username: username },
                headers: { 'Content-Type': 'multipart/form-data' }
            });
            setClassImportResult(res.data);
            await loadClasses();
            await loadStudents({
                targetPage: 1,
                targetKeyword: keyword,
                targetClass: classFilter,
                targetAdmissionYear: admissionYearFilter
            });
        } catch (error) {
            console.error('班级导入失败:', error);
            alert(error.response?.data?.detail || '班级导入失败');
        }
    };

    const handleImportStudents = async () => {
        if (!selectedFile) {
            alert('请选择要上传的文件');
            return;
        }

        const formData = new FormData();
        formData.append('file', selectedFile);

        try {
            const res = await axios.post(`${API_BASE_URL}/api/admin/students/import`, formData, {
                params: { teacher_username: username },
                headers: { 'Content-Type': 'multipart/form-data' }
            });
            setImportResult(res.data);
            await loadStudents({
                targetPage: 1,
                targetKeyword: keyword,
                targetClass: classFilter,
                targetAdmissionYear: admissionYearFilter
            });
            await loadClasses();
            await loadAdmissionYears();
        } catch (error) {
            console.error('导入失败:', error);
            alert(error.response?.data?.detail || '导入失败');
        }
    };

    const handleResetPassword = async (studentId) => {
        if (!window.confirm(`确认将 ${studentId} 的密码重置为 123456 吗？`)) {
            return;
        }

        try {
            await axios.post(
                `${API_BASE_URL}/api/admin/students/${studentId}/reset-password`,
                null,
                { params: { teacher_username: username } }
            );
            alert('密码重置成功');
        } catch (error) {
            console.error('重置密码失败:', error);
            alert(error.response?.data?.detail || '重置密码失败');
        }
    };

    const handleDeleteStudent = async (studentId) => {
        if (!window.confirm(`确定删除学生 ${studentId} 吗？`)) {
            return;
        }

        try {
            await axios.delete(`${API_BASE_URL}/api/admin/students/${studentId}`, {
                params: { teacher_username: username }
            });
            await loadStudents({
                targetPage: page,
                targetKeyword: keyword,
                targetClass: classFilter,
                targetAdmissionYear: admissionYearFilter
            });
            alert('删除学生成功');
        } catch (error) {
            console.error('删除学生失败:', error);
            alert(error.response?.data?.detail || '删除学生失败');
        }
    };

    return (
        <div className="user-management">
            <div className="user-management-toolbar">
                <h2>用户信息查看</h2>
                <div className="user-management-actions">
                    <button onClick={() => handleDownloadTemplate('xlsx')}>下载模板(xlsx)</button>
                    <button onClick={() => handleDownloadTemplate('csv')}>下载模板(csv)</button>
                    <button onClick={() => {
                        setImportResult(null);
                        setSelectedFile(null);
                        setShowImportModal(true);
                    }}>学生信息导入</button>
                    <button onClick={handleOpenClassModal}>班级管理</button>
                </div>
            </div>

            <div className="user-filters">
                <input
                    type="text"
                    placeholder="请输入学号或姓名"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                />
                <select
                    value={classFilter}
                    onChange={(e) => setClassFilter(e.target.value)}
                >
                    <option value="">全部班级</option>
                    {classes.map((item) => (
                        <option key={item.id} value={item.name}>{item.name}</option>
                    ))}
                </select>
                <select
                    value={admissionYearFilter}
                    onChange={(e) => setAdmissionYearFilter(e.target.value)}
                >
                    <option value="">全部入学年级</option>
                    {admissionYearOptions.map((item) => (
                        <option key={item.value} value={item.value}>{item.label}</option>
                    ))}
                </select>
                <button onClick={handleSearch}>搜索</button>
                <button onClick={handleResetSearch}>重置</button>
            </div>

            <div className="user-table-wrap">
                {loading ? (
                    <div className="user-placeholder">加载中...</div>
                ) : students.length === 0 ? (
                    <div className="user-placeholder">暂无学生数据</div>
                ) : (
                    <table className="user-table">
                        <thead>
                            <tr>
                                <th>用户名</th>
                                <th>学号</th>
                                <th>单位名称</th>
                                <th>真实姓名</th>
                                <th>入学年级</th>
                                <th>所属班级</th>
                                <th>用户类型</th>
                                <th>操作</th>
                            </tr>
                        </thead>
                        <tbody>
                            {students.map((item) => (
                                <tr key={item.student_id}>
                                    <td>{item.username}</td>
                                    <td>{item.student_id}</td>
                                    <td>{item.organization}</td>
                                    <td>{item.real_name}</td>
                                    <td>{item.admission_year_label || (item.admission_year ? `${item.admission_year}级` : '-')}</td>
                                    <td>{item.class_name}</td>
                                    <td>{item.role}</td>
                                    <td>
                                        <button onClick={() => handleResetPassword(item.student_id)}>重置密码</button>
                                        <button
                                            className="danger-btn"
                                            onClick={() => handleDeleteStudent(item.student_id)}
                                        >
                                            删除
                                        </button>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                )}
            </div>

            <div className="user-pagination">
                <span>共 {total} 条</span>
                <button
                    disabled={page <= 1}
                    onClick={() => loadStudents({
                        targetPage: page - 1,
                        targetKeyword: keyword,
                        targetClass: classFilter,
                        targetAdmissionYear: admissionYearFilter
                    })}
                >
                    上一页
                </button>
                <span>{page} / {totalPages}</span>
                <button
                    disabled={page >= totalPages}
                    onClick={() => loadStudents({
                        targetPage: page + 1,
                        targetKeyword: keyword,
                        targetClass: classFilter,
                        targetAdmissionYear: admissionYearFilter
                    })}
                >
                    下一页
                </button>
            </div>

            {showClassModal && (
                <div className="user-modal-overlay" onClick={() => setShowClassModal(false)}>
                    <div className="user-modal" onClick={(e) => e.stopPropagation()}>
                        <h3>班级管理</h3>
                        <div className="class-create-row">
                            <input
                                type="text"
                                placeholder="输入班级名称"
                                value={newClassName}
                                onChange={(e) => setNewClassName(e.target.value)}
                            />
                            <button onClick={handleCreateClass}>新增班级</button>
                        </div>
                        <div className="class-import-panel">
                            <div className="class-import-header">
                                <span>批量导入格式：入学年级 / 专业 / 班级</span>
                                <div className="class-import-template-actions">
                                    <button onClick={() => handleDownloadClassTemplate('xlsx')}>下载班级模板(xlsx)</button>
                                    <button onClick={() => handleDownloadClassTemplate('csv')}>下载班级模板(csv)</button>
                                </div>
                            </div>
                            <div className="class-import-input-row">
                                <input
                                    type="file"
                                    accept=".xlsx,.csv"
                                    onChange={(e) => setSelectedClassFile(e.target.files?.[0] || null)}
                                />
                                <button onClick={handleImportClasses}>上传并导入班级</button>
                            </div>
                            <div className="import-file-name">
                                {selectedClassFile ? `已选择: ${selectedClassFile.name}` : '未选择班级导入文件'}
                            </div>
                            {classImportResult && (
                                <div className="import-result">
                                    <p>总行数: {classImportResult.total_rows}</p>
                                    <p>成功: {classImportResult.success_count}</p>
                                    <p>跳过: {classImportResult.skipped_count}</p>
                                    <p>失败: {classImportResult.failed_count}</p>
                                    {classImportResult.errors?.length > 0 && (
                                        <div className="import-errors">
                                            <h4>错误明细</h4>
                                            <ul>
                                                {classImportResult.errors.map((item, index) => (
                                                    <li key={`${item.row || 'na'}-class-${index}`}>
                                                        行{item.row || '-'}: {item.reason}
                                                    </li>
                                                ))}
                                            </ul>
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                        <div className="class-list">
                            {classes.length === 0 ? (
                                <div className="user-placeholder">暂无班级</div>
                            ) : (
                                <table className="user-table">
                                    <thead>
                                        <tr>
                                            <th>班级名称</th>
                                            <th>创建人</th>
                                            <th>创建时间</th>
                                            <th>操作</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {classes.map((item) => (
                                            <tr key={item.id}>
                                                <td>{item.name}</td>
                                                <td>{item.created_by}</td>
                                                <td>{new Date(item.created_at).toLocaleString()}</td>
                                                <td>
                                                    <button
                                                        className="danger-btn"
                                                        onClick={() => handleDeleteClass(item.id, item.name)}
                                                    >
                                                        删除
                                                    </button>
                                                </td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            )}
                        </div>
                        <div className="user-modal-actions">
                            <button onClick={() => setShowClassModal(false)}>关闭</button>
                        </div>
                    </div>
                </div>
            )}

            {showImportModal && (
                <div className="user-modal-overlay" onClick={() => setShowImportModal(false)}>
                    <div className="user-modal" onClick={(e) => e.stopPropagation()}>
                        <h3>学生信息导入</h3>
                        <input
                            type="file"
                            accept=".xlsx,.csv"
                            onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
                        />
                        <div className="import-file-name">
                            {selectedFile ? `已选择: ${selectedFile.name}` : '未选择文件'}
                        </div>
                        <div className="user-modal-actions">
                            <button onClick={() => setShowImportModal(false)}>取消</button>
                            <button onClick={handleImportStudents}>上传并导入</button>
                        </div>

                        {importResult && (
                            <div className="import-result">
                                <p>总行数: {importResult.total_rows}</p>
                                <p>成功: {importResult.success_count}</p>
                                <p>跳过: {importResult.skipped_count}</p>
                                <p>失败: {importResult.failed_count}</p>
                                {importResult.errors?.length > 0 && (
                                    <div className="import-errors">
                                        <h4>错误明细</h4>
                                        <ul>
                                            {importResult.errors.map((item, index) => (
                                                <li key={`${item.row}-${item.student_id}-${index}`}>
                                                    行{item.row} 学号[{item.student_id || '-'}]: {item.reason}
                                                </li>
                                            ))}
                                        </ul>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                </div>
            )}
        </div>
    );
}

export default TeacherUserManagement;
