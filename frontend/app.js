// ===== 前端交互逻辑（F2 MVP）=====

// ----- 配置信息 -----
const API_BASE = 'http://127.0.0.1:8000/api';

// 全局状态：当前选中的职位ID（用于触发分析）
let currentJobId = null;
// 全局状态：缓存职位列表
let jobsCache = [];
// 全局状态：当前弹窗展示的筛选结果ID（用于人工复核）
let currentResultId = null;

// ----- 通用请求函数 -----
// 当前用户ID：仅在「开发模式」（后端 AUTH_MODE=header）下作为身份来源。
// 可在浏览器控制台通过 localStorage.setItem('currentUserId', '2') 切换到 INTERVIEWER 验证权限
function getCurrentUserId() {
    return localStorage.getItem('currentUserId') || '1';
}

// 认证头：优先 JWT（生产模式），无 token 时回退 X-User-Id（开发模式兼容）
function getAuthHeaders() {
    const token = localStorage.getItem('authToken');
    if (token) {
        return { 'Authorization': 'Bearer ' + token };
    }
    return { 'X-User-Id': getCurrentUserId() };
}

// 当前登录用户（从 localStorage 缓存读取，仅用于界面展示）
function getCurrentUser() {
    try {
        return JSON.parse(localStorage.getItem('currentUser') || 'null');
    } catch (e) {
        return null;
    }
}

async function request(url, method = 'GET', data = null) {
    const options = {
        method: method,
        headers: Object.assign({ 'Content-Type': 'application/json' }, getAuthHeaders())
    };
    if (data) {
        options.body = JSON.stringify(data);
    }
    const response = await fetch(API_BASE + url, options);

    // 401 统一处理：清除本地凭证并提示登录
    // 区分两种情况：从未登录（首次进入）与 token 过期，提示语不同
    if (response.status === 401) {
        const hadToken = !!localStorage.getItem('authToken');
        localStorage.removeItem('authToken');
        localStorage.removeItem('currentUser');
        renderCurrentUser(null);
        showLoginModal(hadToken ? '登录已失效，请重新登录' : '请先登录后使用系统');
        throw new Error(hadToken ? '登录已失效，请重新登录' : '请先登录');
    }

    if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || '请求失败');
    }
    return response.json();
}

// ----- 登录 / 退出 -----
async function login(username, password) {
    const resp = await fetch(API_BASE + '/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: username, password: password })
    });
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(body.detail || '登录失败');
    }
    localStorage.setItem('authToken', body.access_token);
    localStorage.setItem('currentUser', JSON.stringify(body.user));
    return body.user;
}

function logout() {
    localStorage.removeItem('authToken');
    localStorage.removeItem('currentUser');
    location.reload();
}

// 登录弹窗显示/隐藏
function showLoginModal(message) {
    const mask = document.getElementById('login-mask');
    if (!mask) return;
    const tip = document.getElementById('login-tip');
    if (tip) {
        tip.textContent = message || '';
        tip.style.display = message ? 'block' : 'none';
    }
    mask.classList.remove('hidden');
}

function hideLoginModal() {
    const mask = document.getElementById('login-mask');
    if (mask) mask.classList.add('hidden');
}

// 提交登录表单
async function handleLoginSubmit() {
    const username = document.getElementById('login-username').value.trim();
    const password = document.getElementById('login-password').value;
    const errBox = document.getElementById('login-error');
    if (errBox) errBox.textContent = '';

    if (!username || !password) {
        if (errBox) errBox.textContent = '请输入用户名和密码';
        return;
    }

    try {
        const user = await login(username, password);
        hideLoginModal();
        renderCurrentUser(user);
        // 登录成功后重新加载数据
        await renderJobs();
        refreshJobSelect();
        await renderCandidates();
    } catch (error) {
        if (errBox) errBox.textContent = error.message;
    }
}

// 顶部显示当前用户与退出按钮
function renderCurrentUser(user) {
    const box = document.getElementById('current-user-box');
    if (!box) return;
    if (user) {
        box.innerHTML = '<span class="user-name">' + escapeHtml(user.display_name || user.username) +
            ' <em class="user-role">' + escapeHtml(user.role) + '</em></span>' +
            '<button class="btn btn-link" onclick="logout()">退出</button>';
    } else {
        box.innerHTML = '<button class="btn btn-link" onclick="showLoginModal()">登录</button>';
    }
}

// ----- 职位相关 API -----
async function saveJob(jobData) {
    return request('/jobs/', 'POST', jobData);
}

async function updateJob(jobId, jobData) {
    return request(`/jobs/${jobId}`, 'PUT', jobData);
}

async function deleteJob(jobId) {
    return request(`/jobs/${jobId}`, 'DELETE');
}

async function getJobs() {
    return request('/jobs/');
}

// ----- 候选人相关 API -----
async function submitCandidate(candidateData) {
    return request('/candidates/', 'POST', candidateData);
}

async function getCandidates() {
    return request('/candidates/');
}

// ----- 筛选分析相关 API -----
async function startAnalysis(jobId, candidateId) {
    return request('/screening/analyze', 'POST', { job_id: jobId, candidate_id: candidateId });
}

async function getResultByCandidate(candidateId) {
    return request(`/screening/results/${candidateId}`);
}

async function submitReview(resultId, decision, comment = '') {
    return request('/screening/review', 'POST', { result_id: resultId, decision, comment });
}

// ===== 页面切换 =====
function switchTab(tab) {
    // 切换导航按钮高亮
    document.getElementById('tab-jobs').classList.toggle('active', tab === 'jobs');
    document.getElementById('tab-candidates').classList.toggle('active', tab === 'candidates');
    // 切换页面显示
    document.getElementById('page-jobs').classList.toggle('active', tab === 'jobs');
    document.getElementById('page-candidates').classList.toggle('active', tab === 'candidates');
    // 切换到候选人页时刷新数据
    if (tab === 'candidates') {
        refreshJobSelect();
        renderCandidates();
    }
}

// ===== 职位要求行（动态添加/删除）=====
function addRequirementRow(text = '', type = '必须', keyword = '') {
    const container = document.getElementById('requirement-rows');
    const row = document.createElement('div');
    row.className = 'requirement-row';
    row.innerHTML = `
        <input class="req-text" type="text" placeholder="要求描述，例如：熟悉 Python" value="">
        <select class="req-type">
            <option value="必须">必须</option>
            <option value="加分">加分</option>
        </select>
        <input class="req-keyword" type="text" placeholder="匹配关键词（可选）" value="">
        <button class="btn-remove" onclick="removeRequirementRow(this)" title="删除该要求">×</button>
    `;
    row.querySelector('.req-text').value = text;
    row.querySelector('.req-type').value = type;
    row.querySelector('.req-keyword').value = keyword;
    container.appendChild(row);
}

function removeRequirementRow(btn) {
    btn.closest('.requirement-row').remove();
}

// ===== 保存职位 =====
async function handleSaveJob() {
    const jobTitle = document.getElementById('job-title').value.trim();
    if (!jobTitle) {
        alert('请填写职位名称');
        return;
    }

    // 收集所有要求行
    const rows = document.querySelectorAll('#requirement-rows .requirement-row');
    const requirements = [];
    rows.forEach((row, index) => {
        const text = row.querySelector('.req-text').value.trim();
        if (!text) return; // 跳过空行
        requirements.push({
            id: `req-${Date.now()}-${index}`,
            text: text,
            type: row.querySelector('.req-type').value,
            keyword: row.querySelector('.req-keyword').value.trim() || null
        });
    });

    if (requirements.length === 0) {
        alert('请至少添加一项职位要求');
        return;
    }

    try {
        const job = await saveJob({ job_title: jobTitle, requirements: requirements });
        alert('职位保存成功！');
        // 清空表单
        document.getElementById('job-title').value = '';
        document.getElementById('requirement-rows').innerHTML = '';
        addRequirementRow();
        // 默认选中新职位
        currentJobId = job.id;
        await renderJobs();
        refreshJobSelect();
    } catch (error) {
        alert('保存失败：' + error.message);
    }
}

// ===== 删除职位 =====
async function handleDeleteJob(jobId) {
    if (!confirm(`确认删除职位 #${jobId}？删除后无法恢复。`)) return;
    try {
        await deleteJob(jobId);
        alert('职位已删除');
        // 如果删的是当前选中的职位，重置
        if (currentJobId === jobId) currentJobId = null;
        await renderJobs();
        refreshJobSelect();
    } catch (error) {
        alert('删除失败：' + error.message);
    }
}

// ===== 编辑职位 =====
let editingJobId = null;

function openEditJobModal(jobId) {
    const job = jobsCache.find(j => j.id === jobId);
    if (!job) return;
    editingJobId = jobId;

    // 填充弹窗
    const rowsHtml = job.requirements.map((req, idx) => `
        <div class="requirement-row">
            <input class="req-text" type="text" value="${escapeHtml(req.text)}" placeholder="要求描述">
            <select class="req-type">
                <option value="必须" ${req.type === '必须' ? 'selected' : ''}>必须</option>
                <option value="加分" ${req.type === '加分' ? 'selected' : ''}>加分</option>
            </select>
            <input class="req-keyword" type="text" value="${escapeHtml(req.keyword || '')}" placeholder="关键词（可选）">
            <button class="btn-remove" onclick="this.parentElement.remove()" title="删除">×</button>
        </div>
    `).join('');

    document.getElementById('modal-body').innerHTML = `
        <div class="report-section">
            <h3>编辑职位 #${jobId}：${escapeHtml(job.job_title)}</h3>
            <div class="form-row">
                <label>职位名称</label>
                <input id="edit-job-title" type="text" value="${escapeHtml(job.job_title)}">
            </div>
            <div class="form-row">
                <label>职位要求</label>
                <div id="edit-req-rows">${rowsHtml}</div>
                <button class="btn btn-outline btn-small" onclick="addEditRequirementRow()">+ 添加要求</button>
            </div>
            <div class="review-actions">
                <button class="btn btn-primary btn-small" onclick="handleSaveEdit()">保存修改</button>
                <button class="btn btn-outline btn-small" onclick="closeModal()">取消</button>
            </div>
        </div>
    `;
    document.getElementById('modal-mask').classList.remove('hidden');
}

function addEditRequirementRow() {
    const container = document.getElementById('edit-req-rows');
    const row = document.createElement('div');
    row.className = 'requirement-row';
    row.innerHTML = `
        <input class="req-text" type="text" placeholder="要求描述">
        <select class="req-type">
            <option value="必须">必须</option>
            <option value="加分">加分</option>
        </select>
        <input class="req-keyword" type="text" placeholder="关键词（可选）">
        <button class="btn-remove" onclick="this.parentElement.remove()">×</button>
    `;
    container.appendChild(row);
}

async function handleSaveEdit() {
    const title = document.getElementById('edit-job-title').value.trim();
    if (!title) { alert('请填写职位名称'); return; }

    const rows = document.querySelectorAll('#edit-req-rows .requirement-row');
    const requirements = [];
    rows.forEach((row, idx) => {
        const text = row.querySelector('.req-text').value.trim();
        if (!text) return;
        requirements.push({
            id: `req-${Date.now()}-${idx}`,
            text: text,
            type: row.querySelector('.req-type').value,
            keyword: row.querySelector('.req-keyword').value.trim() || null
        });
    });

    if (requirements.length === 0) { alert('请至少保留一项要求'); return; }

    try {
        await updateJob(editingJobId, { job_title: title, requirements: requirements });
        alert('修改已保存');
        editingJobId = null;
        closeModal();
        await renderJobs();
        refreshJobSelect();
    } catch (error) {
        alert('保存失败：' + error.message);
    }
}
async function renderJobs() {
    jobsCache = await getJobs();
    const container = document.getElementById('job-list');
    if (jobsCache.length === 0) {
        container.innerHTML = '<p class="empty-tip">暂无职位，请先在上方配置并保存职位</p>';
        return;
    }
    container.innerHTML = jobsCache.map(job => `
        <div class="job-item">
            <div>
                <div class="job-title">#${job.id} ${job.job_title}${job.id === currentJobId ? '（当前选中）' : ''}</div>
                <div class="job-meta">${job.requirements.length} 项要求：${job.requirements.map(r => r.text).join('、')}</div>
            </div>
            <div class="job-item-actions">
                <button class="btn btn-outline btn-small" onclick="selectJob(${job.id})">选为分析目标</button>
                <button class="btn btn-outline btn-small" onclick="openEditJobModal(${job.id})">编辑</button>
                <button class="btn btn-danger btn-small" onclick="handleDeleteJob(${job.id})">删除</button>
            </div>
        </div>
    `).join('');
}

// 选择当前职位
function selectJob(jobId) {
    currentJobId = jobId;
    renderJobs();
    refreshJobSelect();
}

// ===== 候选人页：职位下拉框 =====
function refreshJobSelect() {
    const select = document.getElementById('job-select');
    if (jobsCache.length === 0) {
        select.innerHTML = '<option value="">暂无职位，请先配置</option>';
        return;
    }
    // 若当前未选中职位，默认选第一个
    if (!currentJobId || !jobsCache.some(j => j.id === currentJobId)) {
        currentJobId = jobsCache[0].id;
    }
    select.innerHTML = jobsCache.map(job =>
        `<option value="${job.id}" ${job.id === currentJobId ? 'selected' : ''}>#${job.id} ${job.job_title}</option>`
    ).join('');
}

function onJobSelectChange(value) {
    currentJobId = value ? parseInt(value) : null;
    renderJobs();
}

// 获取当前选中的职位ID
function getCurrentJobId() {
    return currentJobId;
}

// ===== 简历文件识别与解析（PDF / Word / 图片 OCR）=====
const MAX_RESUME_FILE_SIZE = 10 * 1024 * 1024;
const SUPPORTED_RESUME_EXTS = ['.pdf', '.docx', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff'];

// 渲染解析状态提示（type: is-loading / is-success / is-error）
function setParseStatus(type, message, warnings) {
    const box = document.getElementById('resume-parse-status');
    if (!box) return;
    const warningHtml = (warnings || [])
        .map(w => `<span class="parse-warning">⚠ ${escapeHtml(w)}</span>`)
        .join('');
    box.className = 'parse-status ' + type;
    box.innerHTML = escapeHtml(message) + warningHtml;
}

// 隐藏解析状态提示
function resetParseStatus() {
    const box = document.getElementById('resume-parse-status');
    if (!box) return;
    box.className = 'parse-status hidden';
    box.innerHTML = '';
}

// 校验文件格式与大小，返回错误文案（合法时返回 null）
function validateResumeFile(file) {
    const name = (file.name || '').toLowerCase();
    const dotIndex = name.lastIndexOf('.');
    const ext = dotIndex >= 0 ? name.slice(dotIndex) : '';
    if (!SUPPORTED_RESUME_EXTS.includes(ext)) {
        return `不支持的文件格式 ${ext || '（无扩展名）'}，请上传 PDF / Word(.docx) / 图片`;
    }
    if (file.size > MAX_RESUME_FILE_SIZE) {
        return `文件大小超过 10MB 限制（当前 ${(file.size / 1024 / 1024).toFixed(1)}MB）`;
    }
    return null;
}

// 上传文件到后端解析接口（multipart 上传，不能手动设置 Content-Type）
async function uploadResumeFile(file) {
    const formData = new FormData();
    formData.append('file', file);
    const response = await fetch(API_BASE + '/candidates/parse-resume', {
        method: 'POST',
        // 只带认证头，不设置 Content-Type，让浏览器自动生成 multipart 边界
        headers: getAuthHeaders(),
        body: formData
    });

    if (response.status === 401) {
        const hadToken = !!localStorage.getItem('authToken');
        localStorage.removeItem('authToken');
        localStorage.removeItem('currentUser');
        renderCurrentUser(null);
        showLoginModal(hadToken ? '登录已失效，请重新登录' : '请先登录后使用系统');
        throw new Error(hadToken ? '登录已失效，请重新登录' : '请先登录');
    }

    if (!response.ok) {
        let detail = `HTTP ${response.status}`;
        try {
            const err = await response.json();
            detail = err.detail || detail;
        } catch (e) {
            // 响应不是 JSON，保留状态码提示
        }
        throw new Error(detail);
    }
    return await response.json();
}

// 解析方式的中文描述
function describeParseMode(mode) {
    const map = {
        pdf_text_layer: 'PDF 文本层',
        docx: 'Word 解析',
        local_ocr: '本地 OCR'
    };
    return map[mode] || mode || '未知方式';
}

// 自动回填姓名与当前公司：以本次解析结果为准（拖入新简历即视为新候选人）
function autoFillBasicFields(autoFill) {
    const filled = [];
    if (!autoFill) return filled;

    if (autoFill.name) {
        document.getElementById('candidate-name').value = autoFill.name;
        filled.push('姓名');
    }
    if (autoFill.current_company) {
        document.getElementById('candidate-company').value = autoFill.current_company;
        filled.push('当前公司');
    }
    return filled;
}

// 处理用户选中的简历文件：校验 → 上传解析 → 回填简历全文与基础字段
async function processResumeFile(file) {
    const invalid = validateResumeFile(file);
    if (invalid) {
        setParseStatus('is-error', '❌ ' + invalid);
        return;
    }

    setParseStatus('is-loading', `正在解析《${file.name}》，图片 OCR 可能需要几秒…`);

    try {
        const data = await uploadResumeFile(file);

        if (data.status !== 'success' || !data.text) {
            setParseStatus('is-error', '❌ ' + (data.error || '解析失败'), data.warnings);
            return;
        }

        const textarea = document.getElementById('candidate-resume');
        if (textarea.value.trim() && !confirm('简历全文已有内容，是否用上传文件的识别结果覆盖？')) {
            setParseStatus('is-success', `✅ 《${data.file_name}》解析出 ${data.char_count} 字，已保留原有内容未覆盖`);
            return;
        }

        textarea.value = data.text;

        // 自动填充姓名/当前公司，用户只需在有误时修改
        const filled = autoFillBasicFields(data.auto_fill);
        const fillTip = filled.length
            ? `，已自动填充${filled.join('、')}（如有误请手动修改）`
            : '；未识别到姓名/公司，请手动补充';

        setParseStatus(
            'is-success',
            `✅ 已识别《${data.file_name}》（${data.char_count} 字，${describeParseMode(data.parse_mode)}），已填入简历全文${fillTip}`,
            data.warnings
        );
    } catch (error) {
        setParseStatus('is-error', '❌ 上传失败：' + error.message);
    }
}

// 文件选择框变更
async function handleResumeFileChange(input) {
    const file = input.files && input.files[0];
    input.value = '';  // 清空后允许重复选择同一文件
    if (!file) return;
    await processResumeFile(file);
}

// 初始化拖拽上传（页面加载时绑定一次）
function initResumeDropzone() {
    const dropzone = document.getElementById('resume-dropzone');
    if (!dropzone) return;

    ['dragenter', 'dragover'].forEach(evt => {
        dropzone.addEventListener(evt, e => {
            e.preventDefault();
            e.stopPropagation();
            dropzone.classList.add('dragover');
        });
    });

    ['dragleave', 'drop'].forEach(evt => {
        dropzone.addEventListener(evt, e => {
            e.preventDefault();
            e.stopPropagation();
            dropzone.classList.remove('dragover');
        });
    });

    dropzone.addEventListener('drop', e => {
        const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (file) processResumeFile(file);
    });
}

// ===== 提交候选人 =====
async function handleSubmitCandidate() {
    const name = document.getElementById('candidate-name').value.trim();
    const company = document.getElementById('candidate-company').value.trim();
    const resumeText = document.getElementById('candidate-resume').value.trim();

    if (!name) {
        alert('请填写候选人姓名');
        return;
    }
    if (!resumeText) {
        alert('请粘贴候选人简历全文');
        return;
    }

    try {
        await submitCandidate({
            name: name,
            current_company: company || null,
            resume_text: resumeText
        });
        alert('候选人提交成功！');
        // 清空表单
        document.getElementById('candidate-name').value = '';
        document.getElementById('candidate-company').value = '';
        document.getElementById('candidate-resume').value = '';
        resetParseStatus();
        renderCandidates();
    } catch (error) {
        alert('提交失败：' + error.message);
    }
}

// ===== 状态标签渲染 =====
function renderStatusTag(status) {
    let cls = 'status-pending';
    if (status === '分析中') cls = 'status-running';
    if (status === '已完成') cls = 'status-done';
    return `<span class="status-tag ${cls}">${status}</span>`;
}

// ===== 渲染候选人列表 =====
async function renderCandidates() {
    const candidates = await getCandidates();
    const tbody = document.getElementById('candidate-list');
    if (candidates.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty-tip">暂无候选人，请先提交</td></tr>';
        return;
    }
    tbody.innerHTML = candidates.map(c => {
        // 根据状态渲染不同操作按钮
        let actions = '';
        if (c.status === '待分析') {
            actions = `<button class="btn btn-primary btn-small" onclick="analyzeCandidate(${c.id})">开始分析</button>`;
        } else if (c.status === '分析中') {
            actions = `<button class="btn btn-small" disabled>分析中...</button>`;
        } else if (c.status === '已完成') {
            actions = `<button class="btn btn-success btn-small" onclick="showResultModal(${c.id})">查看AI分析</button>`;
        }
        return `
            <tr>
                <td>${c.id}</td>
                <td>${c.name}</td>
                <td>${c.current_company || '-'}</td>
                <td>${renderStatusTag(c.status)}</td>
                <td>${actions}</td>
            </tr>
        `;
    }).join('');
}

// ===== 核心操作：分析候选人 =====
async function analyzeCandidate(candidateId) {
    try {
        // 获取当前选中的职位ID
        const jobId = getCurrentJobId();
        if (!jobId) {
            alert('请先创建或选择一个职位');
            return;
        }
        const result = await startAnalysis(jobId, candidateId);
        // 后端降级兜底：AI 不可用时返回 status=degraded，不视为致命错误
        if (result && result.status === 'degraded') {
            alert(result.message || 'AI分析暂时不可用，请人工评估');
        } else {
            alert('分析完成！');
        }
        renderCandidates();
    } catch (error) {
        alert('分析失败：' + error.message);
        renderCandidates();
    }
}

// ===== 弹窗：查看AI分析报告 =====
async function showResultModal(candidateId) {
    try {
        const result = await getResultByCandidate(candidateId);
        currentResultId = result.id;

        // 渲染三类匹配结果（insufficient 列表中，基于知识库驳回的 reason 用橙色高亮）
        const renderReqList = (list, cls, dotCls, title, isInsufficientList = false) => `
            <div class="report-section">
                <h3><span class="dot ${dotCls}"></span>${title}（${list.length}）</h3>
                ${list.length === 0 ? '<p class="empty-tip">无</p>' : list.map(item => {
                    // 证据不足列表中，reason 含"企业"关键词的判定为知识库驳回 → 橙色高亮
                    const reason = item.reason || '';
                    const isKbRejected = isInsufficientList && reason.includes('企业');
                    const itemCls = `${cls}${isKbRejected ? ' kb-rejected' : ''}`;
                    const reasonHtml = isKbRejected
                        ? `<span class="kb-rejected-reason">${escapeHtml(reason)}</span>`
                        : escapeHtml(item.evidence || reason);
                    return `
                        <div class="req-item ${itemCls}">
                            <div class="req-name">${escapeHtml(item.requirement || '')}</div>
                            <div class="req-evidence">${reasonHtml}</div>
                        </div>
                    `;
                }).join('')}
            </div>
        `;

        const decisionText = { passed: '推荐面试', pending: '待定', rejected: '淘汰' };

        // AI 模式状态条：实时/主动Mock/异常降级（模型名从后端动态获取）
        const aiMode = result.ai_mode || 'mock';
        const aiModel = result.ai_model || '';
        const aiModeBadge = (() => {
            if (aiMode === 'live') {
                return `<div class="ai-mode-badge ai-mode-live"><span class="dot dot-green"></span>真实 AI 分析（DashScope / ${escapeHtml(aiModel)}）</div>`;
            } else if (aiMode === 'mock_fallback') {
                const err = result.ai_error || '';
                return `<div class="ai-mode-badge ai-mode-fallback"><span class="dot dot-red"></span>AI 调用失败，已降级 Mock（${escapeHtml(err.slice(0, 60))}）</div>`;
            } else {
                return `<div class="ai-mode-badge ai-mode-mock"><span class="dot dot-yellow"></span>Mock 模式演示（关键词匹配）</div>`;
            }
        })();

        // 知识库增强提示（放在弹窗最顶部，最显眼位置）
        const kbNotice = result.knowledge_used
            ? '<div class="kb-notice-banner">📚 已结合企业知识库标准进行比对</div>'
            : '';

        document.getElementById('modal-body').innerHTML = `
            ${kbNotice}
            ${aiModeBadge}
            ${renderReqList(result.matched, 'matched', 'dot-green', '已满足的要求')}
            ${renderReqList(result.unmatched, 'unmatched', 'dot-red', '未满足的要求')}
            ${renderReqList(result.insufficient, 'insufficient', 'dot-yellow', '证据不足的要求', true)}

            <div class="report-section">
                <h3><span class="dot dot-green"></span>主要优势</h3>
                <div class="report-text">${escapeHtml(result.advantages || '无')}</div>
            </div>

            <div class="report-section">
                <h3><span class="dot dot-red"></span>主要风险</h3>
                <div class="report-text">${escapeHtml(result.risks || '无')}</div>
            </div>

            <div class="report-section">
                <h3><span class="dot dot-yellow"></span>建议面试问题</h3>
                <ol class="question-list">
                    ${(result.suggested_questions || []).map(q => `<li>${escapeHtml(q)}</li>`).join('')}
                </ol>
            </div>

            <div class="report-section">
                <h3><span class="dot dot-green"></span>AI建议下一步</h3>
                <span class="next-step">${escapeHtml(result.suggest_next_step || '-')}</span>
            </div>

            <div class="review-section">
                <h3>人工复核</h3>
                ${result.need_human_review ? `
                    <textarea id="review-comment" class="review-comment" rows="2"
                        placeholder="复核备注（可选）"></textarea>
                    <div class="review-actions">
                        <button class="btn btn-success btn-small" onclick="confirmReview('passed')">通过（推荐面试）</button>
                        <button class="btn btn-warning btn-small" onclick="confirmReview('pending')">待定</button>
                        <button class="btn btn-danger btn-small" onclick="confirmReview('rejected')">淘汰</button>
                    </div>
                ` : `
                    <span class="reviewed-badge">已完成复核：${decisionText[result.human_decision] || result.human_decision || '-'}</span>
                    ${result.human_comment ? `<div class="report-text" style="margin-top:8px;">备注：${escapeHtml(result.human_comment)}</div>` : ''}
                `}
            </div>
        `;

        document.getElementById('modal-mask').classList.remove('hidden');
    } catch (error) {
        alert('获取分析报告失败：' + error.message);
    }
}

// ===== 核心操作：人工复核 =====
async function confirmReview(decision) {
    try {
        const comment = document.getElementById('review-comment') ?
            document.getElementById('review-comment').value.trim() : '';
        await submitReview(currentResultId, decision, comment);
        alert(`已确认：${decision === 'passed' ? '推荐面试' : decision === 'rejected' ? '淘汰' : '待定'}`);
        closeModal();
        renderCandidates();
    } catch (error) {
        alert('提交失败：' + error.message);
    }
}

// ===== 弹窗关闭 =====
function closeModal() {
    document.getElementById('modal-mask').classList.add('hidden');
    currentResultId = null;
}

// 点击遮罩区域关闭弹窗（点击弹窗内部不关闭）
function closeModalOnMask(event) {
    if (event.target === event.currentTarget) {
        closeModal();
    }
}

// ===== 工具函数：HTML转义（防止简历内容破坏页面结构）=====
function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

// 环境标识：非开发环境在页面右下角显示角标，避免在预发/生产环境误操作
async function showEnvBadge() {
    try {
        const base = API_BASE.replace(/\/api$/, '');
        const resp = await fetch(base + '/ready');
        if (!resp.ok) return;
        const data = await resp.json();
        const env = String(data.env || 'development').toLowerCase();
        if (env === 'development') return;

        const badge = document.createElement('div');
        badge.className = 'env-badge env-' + env;
        badge.textContent = env === 'production' ? 'PRODUCTION' : env.toUpperCase();
        document.body.appendChild(badge);
    } catch (e) {
        // 角标只是辅助提示，失败不影响主流程
    }
}

// ===== 页面初始化 =====
window.addEventListener('DOMContentLoaded', async () => {
    // 默认添加一条空的要求行
    addRequirementRow();
    // 绑定简历文件拖拽上传
    initResumeDropzone();

    // 展示当前登录用户（没有则显示「登录」按钮）
    renderCurrentUser(getCurrentUser());

    // 非开发环境显示角标（staging 橙色 / production 红色）
    showEnvBadge();

    // 有 token 时先校验是否仍然有效，失效会自动弹登录框
    if (localStorage.getItem('authToken')) {
        try {
            const me = await request('/auth/me');
            renderCurrentUser(me);
        } catch (e) {
            // 401 已由 request 内部弹出登录框，这里无需重复提示
        }
    }

    try {
        await renderJobs();
        refreshJobSelect();
        await renderCandidates();
    } catch (error) {
        // 认证类错误已由 request 内部提示，只在其他错误时提示后端未启动
        if (!String(error.message).includes('登录')) {
            alert('后端服务连接失败，请先启动后端（backend 目录下执行 python run.py）');
        }
    }
});
