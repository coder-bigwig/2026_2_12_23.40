import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import mammoth from 'mammoth';
import * as XLSX from 'xlsx';
import './FloatingAIAssistant.css';
import { DEFAULT_AI_ASSISTANT_CONFIG, loadAIConfigFromServer, readAIConfig } from './aiAssistantConfig';

const API_BASE_URL = process.env.REACT_APP_API_URL || '';

const POSITION_STORAGE_KEY = 'floating_ai_window_position';
const SIZE_STORAGE_KEY = 'floating_ai_window_size';
const DEEP_THINK_STORAGE_KEY = 'floating_ai_deep_thinking';
const WEB_SEARCH_STORAGE_KEY = 'floating_ai_web_search';

const WINDOW_EDGE_GAP = 12;
const WINDOW_DEFAULT_WIDTH = 420;
const WINDOW_DEFAULT_HEIGHT = 700;
const WINDOW_MIN_WIDTH = 340;
const WINDOW_MIN_HEIGHT = 440;

const MAX_ATTACHMENTS = 6;
const MAX_FILE_SIZE = 8 * 1024 * 1024;
const MAX_TEXT_LENGTH = 12000;
const SEARCH_RESULT_LIMIT = 4;
const DATE_TIME_QUERY_REGEX = /((今天|现在|当前).*(几号|日期|时间|几点|星期)|((几号|日期|时间|几点|星期).*(今天|现在|当前))|(what\s+date|what\s+time|current\s+date|current\s+time|today'?s\s+date)|(北京时间|上海时间|中国时间))/i;

const TEXT_FILE_EXTENSIONS = new Set([
    'txt', 'md', 'markdown', 'json', 'js', 'jsx', 'ts', 'tsx', 'py',
    'java', 'c', 'cpp', 'h', 'hpp', 'css', 'html', 'xml', 'yaml', 'yml',
    'sql', 'csv', 'tsv', 'log', 'ipynb'
]);

const QUICK_QUESTIONS = [
    '帮我制定一个 Python 基础实验学习计划',
    '这段报错该怎么排查？',
    '请解释一下这个算法的时间复杂度',
    '给我一个实验报告总结模板'
];

const WELCOME_MESSAGE = {
    role: 'assistant',
    content: '你好，我是福州理工学院 AI 编程实践教学平台小助手。你可以直接提问，也可以上传文件/图片。'
};

function clamp(value, min, max) {
    return Math.min(Math.max(value, min), max);
}

function getFileExt(name) {
    const parts = String(name || '').toLowerCase().split('.');
    return parts.length > 1 ? parts.pop() : '';
}

function truncateText(text, maxLen = MAX_TEXT_LENGTH) {
    if (!text) return '';
    if (text.length <= maxLen) return text;
    return `${text.slice(0, maxLen)}\n\n[内容较长，已截断]`;
}

function formatFileSize(size) {
    const bytes = Number(size || 0);
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function cleanMarkdownDecorations(plainText) {
    return String(plainText || '')
        .replace(/^\s{0,3}#{1,6}\s+/gm, '')
        .replace(/\*\*(.*?)\*\*/g, '$1')
        .replace(/\r\n/g, '\n');
}

function removeIrrelevantSearchNotice(text) {
    let output = String(text || '');
    output = output.replace(/\[WEB_SEARCH_CONTEXT_START\][\s\S]*?\[WEB_SEARCH_CONTEXT_END\]/g, '\n');

    const noisyParagraphPatterns = [
        /(?:^|\n)\s*(?:关于联网搜索参考的说明|联网搜索参考说明|关于搜索参考的说明)\s*[:：][\s\S]*?(?=\n\s*\n|$)/g,
        /(?:^|\n)\s*(?:教学友好提示|联网搜索提示|联网搜索参考提示)\s*[:：][\s\S]*?(?=\n\s*\n|$)/g,
        /^\s*>\s*.*(?:系统时间|内部系统时间|日期时间函数|datetime\.now|LocalDate\.now).*$/gim
    ];
    noisyParagraphPatterns.forEach((pattern) => {
        output = output.replace(pattern, '\n');
    });

    return output.replace(/\n{3,}/g, '\n\n').trim();
}

function isDateTimeQuestion(text) {
    return DATE_TIME_QUERY_REGEX.test(String(text || '').trim());
}

function formatTimeDisplay(isoValue) {
    if (!isoValue) return '';
    const date = new Date(isoValue);
    if (Number.isNaN(date.getTime())) return '';
    const datePart = date.toLocaleDateString('zh-CN', {
        year: 'numeric',
        month: 'long',
        day: 'numeric',
        weekday: 'long'
    });
    const timePart = date.toLocaleTimeString('zh-CN', {
        hour12: false,
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit'
    });
    return `${datePart} ${timePart}`;
}
function sanitizeAssistantText(content) {
    const source = String(content || '');
    const codeFencePattern = /```[\s\S]*?```/g;
    let result = '';
    let lastIndex = 0;
    let match;

    while ((match = codeFencePattern.exec(source)) !== null) {
        const start = match.index;
        if (start > lastIndex) {
            result += cleanMarkdownDecorations(source.slice(lastIndex, start));
        }
        result += match[0];
        lastIndex = start + match[0].length;
    }

    if (lastIndex < source.length) {
        result += cleanMarkdownDecorations(source.slice(lastIndex));
    }

    return removeIrrelevantSearchNotice(result);
}

function splitByCodeFence(text) {
    const source = String(text || '');
    const blocks = [];
    const pattern = /```([a-zA-Z0-9_-]+)?\n?([\s\S]*?)```/g;
    let lastIndex = 0;
    let match;

    while ((match = pattern.exec(source)) !== null) {
        const [full, lang, code] = match;
        const start = match.index;
        if (start > lastIndex) {
            blocks.push({ type: 'text', content: source.slice(lastIndex, start) });
        }
        blocks.push({ type: 'code', lang: lang || '', content: code || '' });
        lastIndex = start + full.length;
    }

    if (lastIndex < source.length) {
        blocks.push({ type: 'text', content: source.slice(lastIndex) });
    }

    if (blocks.length === 0) {
        blocks.push({ type: 'text', content: source });
    }

    return blocks;
}

function readFileAsText(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('读取文件文本失败'));
        reader.readAsText(file);
    });
}

function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('读取图片失败'));
        reader.readAsDataURL(file);
    });
}

async function extractPdfText(file) {
    const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs');
    const buffer = await file.arrayBuffer();
    const loadingTask = pdfjs.getDocument({ data: new Uint8Array(buffer), disableWorker: true });
    const doc = await loadingTask.promise;
    const maxPages = Math.min(doc.numPages, 10);
    let output = '';

    for (let pageIndex = 1; pageIndex <= maxPages; pageIndex += 1) {
        const page = await doc.getPage(pageIndex);
        const textContent = await page.getTextContent();
        const pageText = (textContent.items || [])
            .map((item) => item.str || '')
            .join(' ')
            .replace(/\s+/g, ' ')
            .trim();
        if (pageText) {
            output += `[第${pageIndex}页] ${pageText}\n`;
        }
        if (output.length >= MAX_TEXT_LENGTH) break;
    }

    if (!output.trim()) {
        return '未提取到可读文字（可能是扫描版 PDF）。';
    }
    return truncateText(output);
}

async function extractDocxText(file) {
    const buffer = await file.arrayBuffer();
    const result = await mammoth.extractRawText({ arrayBuffer: buffer });
    const text = (result.value || '').trim();
    return text ? truncateText(text) : '未提取到可读文字。';
}

async function extractExcelText(file) {
    const buffer = await file.arrayBuffer();
    const workbook = XLSX.read(buffer, { type: 'array' });
    const selectedSheets = workbook.SheetNames.slice(0, 3);
    let output = '';

    selectedSheets.forEach((sheetName) => {
        const sheet = workbook.Sheets[sheetName];
        const csv = XLSX.utils.sheet_to_csv(sheet, { blankrows: false }).trim();
        if (csv) {
            output += `[工作表 ${sheetName}]\n${csv}\n\n`;
        }
    });

    return output.trim() ? truncateText(output) : '未提取到可读数据。';
}

function createAttachmentId(file) {
    return `${file.name}-${file.size}-${file.lastModified}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

async function parseAttachment(file) {
    const base = {
        id: createAttachmentId(file),
        name: file.name,
        size: file.size,
        ext: getFileExt(file.name),
        kind: 'text',
        status: 'ready',
        extractedText: '',
        previewUrl: '',
        error: ''
    };

    if (file.size > MAX_FILE_SIZE) {
        return { ...base, kind: 'unsupported', status: 'error', error: `文件过大，最大 ${formatFileSize(MAX_FILE_SIZE)}` };
    }

    const mime = String(file.type || '').toLowerCase();
    const ext = base.ext;

    try {
        if (mime.startsWith('image/')) {
            return { ...base, kind: 'image', previewUrl: await readFileAsDataUrl(file) };
        }

        if (ext === 'pdf') {
            return { ...base, kind: 'pdf', extractedText: await extractPdfText(file) };
        }

        if (ext === 'doc') {
            return { ...base, kind: 'unsupported', status: 'error', error: '暂不支持 .doc，请另存为 .docx 后上传' };
        }

        if (ext === 'docx') {
            return { ...base, kind: 'docx', extractedText: await extractDocxText(file) };
        }

        if (ext === 'xlsx' || ext === 'xls') {
            return { ...base, kind: 'excel', extractedText: await extractExcelText(file) };
        }

        if (ext === 'csv' || ext === 'tsv') {
            return { ...base, kind: 'excel', extractedText: truncateText(await readFileAsText(file)) };
        }

        if (TEXT_FILE_EXTENSIONS.has(ext) || mime.startsWith('text/') || mime.includes('json') || mime.includes('xml')) {
            return { ...base, kind: 'text', extractedText: truncateText(await readFileAsText(file)) };
        }

        return { ...base, kind: 'unsupported', status: 'error', error: '暂不支持该格式，建议上传 txt/md/pdf/docx/xlsx/csv 或图片' };
    } catch (error) {
        return { ...base, kind: 'unsupported', status: 'error', error: error instanceof Error ? error.message : '解析失败' };
    }
}

function kindLabel(kind) {
    switch (kind) {
    case 'image':
        return '图片';
    case 'pdf':
        return 'PDF';
    case 'docx':
        return 'Word';
    case 'excel':
        return 'Excel';
    case 'text':
        return '文本';
    default:
        return '附件';
    }
}

function buildAttachmentContext(attachment) {
    if (attachment.kind === 'image') {
        return `[图片附件] ${attachment.name}（已上传并可预览；当前版本未启用 OCR 识别）`;
    }
    const text = String(attachment.extractedText || '').trim();
    return text ? `[附件内容 ${attachment.name}]\n${text}` : `[附件] ${attachment.name}（无可提取文本）`;
}

function renderMessageContent(content) {
    const blocks = splitByCodeFence(content);
    return blocks.map((block, index) => {
        if (block.type === 'code') {
            return (
                <div className="floating-ai-code-wrap" key={`code-${index}`}>
                    {block.lang ? <div className="floating-ai-code-lang">{block.lang}</div> : null}
                    <pre className="floating-ai-code-block"><code>{block.content}</code></pre>
                </div>
            );
        }

        const lines = String(block.content || '').split('\n');
        return (
            <p key={`text-${index}`} className="floating-ai-text-block">
                {lines.map((line, lineIndex) => (
                    <React.Fragment key={`${index}-${lineIndex}`}>
                        {line}
                        {lineIndex < lines.length - 1 ? <br /> : null}
                    </React.Fragment>
                ))}
            </p>
        );
    });
}

function FloatingAIAssistant() {
    const [isOpen, setIsOpen] = useState(false);
    const [draft, setDraft] = useState('');
    const [isSending, setIsSending] = useState(false);
    const [isPreparingFiles, setIsPreparingFiles] = useState(false);
    const [isDragging, setIsDragging] = useState(false);
    const [isResizing, setIsResizing] = useState(false);
    const [errorMessage, setErrorMessage] = useState('');
    const [messages, setMessages] = useState([WELCOME_MESSAGE]);
    const [attachments, setAttachments] = useState([]);
    const [previewImageUrl, setPreviewImageUrl] = useState('');
    const [aiConfig, setAiConfig] = useState(() => readAIConfig());
    const [deepThinking, setDeepThinking] = useState(() => localStorage.getItem(DEEP_THINK_STORAGE_KEY) === '1');
    const [webSearchEnabled, setWebSearchEnabled] = useState(() => localStorage.getItem(WEB_SEARCH_STORAGE_KEY) === '1');
    const [windowPosition, setWindowPosition] = useState(() => {
        try {
            const raw = localStorage.getItem(POSITION_STORAGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!Number.isFinite(parsed?.x) || !Number.isFinite(parsed?.y)) return null;
            return { x: parsed.x, y: parsed.y };
        } catch {
            return null;
        }
    });
    const [windowSize, setWindowSize] = useState(() => {
        try {
            const raw = localStorage.getItem(SIZE_STORAGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!Number.isFinite(parsed?.width) || !Number.isFinite(parsed?.height)) return null;
            return { width: parsed.width, height: parsed.height };
        } catch {
            return null;
        }
    });

    const messageEndRef = useRef(null);
    const fileInputRef = useRef(null);
    const dragStateRef = useRef(null);
    const resizeStateRef = useRef(null);

    const { apiKey, model, chatModel, reasonerModel, baseUrl, systemPrompt } = aiConfig;

    const normalModel = useMemo(
        () => String(chatModel || model || DEFAULT_AI_ASSISTANT_CONFIG.chatModel).trim() || DEFAULT_AI_ASSISTANT_CONFIG.chatModel,
        [chatModel, model]
    );
    const deepModel = useMemo(
        () => String(reasonerModel || DEFAULT_AI_ASSISTANT_CONFIG.reasonerModel).trim() || DEFAULT_AI_ASSISTANT_CONFIG.reasonerModel,
        [reasonerModel]
    );
    const currentModel = deepThinking ? deepModel : normalModel;
    const readyAttachments = useMemo(() => attachments.filter((item) => item.status === 'ready'), [attachments]);

    const normalizedBaseUrl = useMemo(() => {
        const trimmed = String(baseUrl || '').trim();
        return (trimmed || DEFAULT_AI_ASSISTANT_CONFIG.baseUrl).replace(/\/+$/, '');
    }, [baseUrl]);

    const clampSize = useCallback((width, height) => {
        if (typeof window === 'undefined') return { width, height };
        const maxWidth = Math.max(WINDOW_MIN_WIDTH, window.innerWidth - WINDOW_EDGE_GAP * 2);
        const maxHeight = Math.max(WINDOW_MIN_HEIGHT, window.innerHeight - WINDOW_EDGE_GAP * 2);
        return {
            width: Math.round(clamp(width, WINDOW_MIN_WIDTH, maxWidth)),
            height: Math.round(clamp(height, WINDOW_MIN_HEIGHT, maxHeight))
        };
    }, []);

    const clampPosition = useCallback((x, y, widthOverride, heightOverride) => {
        if (typeof window === 'undefined') return { x, y };
        const width = widthOverride || windowSize?.width || WINDOW_DEFAULT_WIDTH;
        const height = heightOverride || windowSize?.height || WINDOW_DEFAULT_HEIGHT;
        const maxX = Math.max(WINDOW_EDGE_GAP, window.innerWidth - width - WINDOW_EDGE_GAP);
        const maxY = Math.max(WINDOW_EDGE_GAP, window.innerHeight - height - WINDOW_EDGE_GAP);
        return {
            x: Math.round(clamp(x, WINDOW_EDGE_GAP, maxX)),
            y: Math.round(clamp(y, WINDOW_EDGE_GAP, maxY))
        };
    }, [windowSize?.height, windowSize?.width]);

    const syncAiConfigFromServer = useCallback(async () => {
        const username = String(localStorage.getItem('username') || '').trim();
        if (!username) return;
        try {
            const remoteConfig = await loadAIConfigFromServer(username);
            if (remoteConfig) {
                setAiConfig(remoteConfig);
            }
        } catch {
            // Keep local fallback when shared config is unavailable.
        }
    }, []);

    useEffect(() => {
        const sync = () => setAiConfig(readAIConfig());
        window.addEventListener('storage', sync);
        window.addEventListener('ai-config-updated', sync);
        return () => {
            window.removeEventListener('storage', sync);
            window.removeEventListener('ai-config-updated', sync);
        };
    }, []);

    useEffect(() => {
        syncAiConfigFromServer();
    }, [syncAiConfigFromServer]);

    useEffect(() => {
        if (isOpen) {
            syncAiConfigFromServer();
        }
    }, [isOpen, syncAiConfigFromServer]);

    useEffect(() => { localStorage.setItem(DEEP_THINK_STORAGE_KEY, deepThinking ? '1' : '0'); }, [deepThinking]);
    useEffect(() => { localStorage.setItem(WEB_SEARCH_STORAGE_KEY, webSearchEnabled ? '1' : '0'); }, [webSearchEnabled]);
    useEffect(() => { if (windowPosition) localStorage.setItem(POSITION_STORAGE_KEY, JSON.stringify(windowPosition)); }, [windowPosition]);
    useEffect(() => { if (windowSize) localStorage.setItem(SIZE_STORAGE_KEY, JSON.stringify(windowSize)); }, [windowSize]);

    useEffect(() => {
        if (isOpen) {
            messageEndRef.current?.scrollIntoView({ behavior: 'smooth' });
        }
    }, [messages, isOpen, isSending]);

    useEffect(() => {
        if (!isOpen) {
            setIsDragging(false);
            setIsResizing(false);
            dragStateRef.current = null;
            resizeStateRef.current = null;
            return;
        }

        const initialSize = windowSize || clampSize(WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT);
        const initialPos = windowPosition
            ? clampPosition(windowPosition.x, windowPosition.y, initialSize.width, initialSize.height)
            : clampPosition(
                window.innerWidth - initialSize.width - WINDOW_EDGE_GAP,
                window.innerHeight - initialSize.height - WINDOW_EDGE_GAP,
                initialSize.width,
                initialSize.height
            );
        setWindowSize(initialSize);
        setWindowPosition(initialPos);
    }, [isOpen, windowPosition, windowSize, clampPosition, clampSize]);

    useEffect(() => {
        const onViewportResize = () => {
            setWindowSize((prev) => {
                if (!prev) return prev;
                const size = clampSize(prev.width, prev.height);
                setWindowPosition((oldPos) => {
                    if (!oldPos) return oldPos;
                    return clampPosition(oldPos.x, oldPos.y, size.width, size.height);
                });
                return size;
            });
        };

        window.addEventListener('resize', onViewportResize);
        return () => window.removeEventListener('resize', onViewportResize);
    }, [clampSize, clampPosition]);

    useEffect(() => {
        if (!isDragging) return undefined;

        const handlePointerMove = (event) => {
            if (!dragStateRef.current) return;
            event.preventDefault();
            const x = event.clientX - dragStateRef.current.offsetX;
            const y = event.clientY - dragStateRef.current.offsetY;
            setWindowPosition(clampPosition(x, y));
        };

        const handlePointerUp = () => {
            dragStateRef.current = null;
            setIsDragging(false);
        };

        window.addEventListener('pointermove', handlePointerMove);
        window.addEventListener('pointerup', handlePointerUp);
        window.addEventListener('pointercancel', handlePointerUp);
        return () => {
            window.removeEventListener('pointermove', handlePointerMove);
            window.removeEventListener('pointerup', handlePointerUp);
            window.removeEventListener('pointercancel', handlePointerUp);
        };
    }, [isDragging, clampPosition]);

    useEffect(() => {
        if (!isResizing) return undefined;

        const handlePointerMove = (event) => {
            const state = resizeStateRef.current;
            if (!state) return;
            event.preventDefault();

            const dx = event.clientX - state.startX;
            const dy = event.clientY - state.startY;

            let left = state.startLeft;
            let top = state.startTop;
            let right = state.startLeft + state.startWidth;
            let bottom = state.startTop + state.startHeight;

            if (state.direction.includes('e')) right += dx;
            if (state.direction.includes('w')) left += dx;
            if (state.direction.includes('s')) bottom += dy;
            if (state.direction.includes('n')) top += dy;

            const leftBound = WINDOW_EDGE_GAP;
            const topBound = WINDOW_EDGE_GAP;
            const rightBound = window.innerWidth - WINDOW_EDGE_GAP;
            const bottomBound = window.innerHeight - WINDOW_EDGE_GAP;

            if (state.direction.includes('w')) {
                left = clamp(left, leftBound, right - WINDOW_MIN_WIDTH);
            }
            if (state.direction.includes('e')) {
                right = clamp(right, left + WINDOW_MIN_WIDTH, rightBound);
            }
            if (state.direction.includes('n')) {
                top = clamp(top, topBound, bottom - WINDOW_MIN_HEIGHT);
            }
            if (state.direction.includes('s')) {
                bottom = clamp(bottom, top + WINDOW_MIN_HEIGHT, bottomBound);
            }

            let width = right - left;
            let height = bottom - top;
            const nextSize = clampSize(width, height);

            if (nextSize.width !== width) {
                if (state.direction.includes('w') && !state.direction.includes('e')) {
                    left = right - nextSize.width;
                } else {
                    right = left + nextSize.width;
                }
                width = nextSize.width;
            }

            if (nextSize.height !== height) {
                if (state.direction.includes('n') && !state.direction.includes('s')) {
                    top = bottom - nextSize.height;
                } else {
                    bottom = top + nextSize.height;
                }
                height = nextSize.height;
            }

            const nextPos = clampPosition(left, top, width, height);
            setWindowSize({ width, height });
            setWindowPosition(nextPos);
        };

        const handlePointerUp = () => {
            resizeStateRef.current = null;
            setIsResizing(false);
        };

        window.addEventListener('pointermove', handlePointerMove);
        window.addEventListener('pointerup', handlePointerUp);
        window.addEventListener('pointercancel', handlePointerUp);
        return () => {
            window.removeEventListener('pointermove', handlePointerMove);
            window.removeEventListener('pointerup', handlePointerUp);
            window.removeEventListener('pointercancel', handlePointerUp);
        };
    }, [isResizing, clampSize, clampPosition]);

    const handleDragStart = (event) => {
        if (event.button !== 0 || isResizing) return;
        if (event.target.closest('button, input, textarea, select, label')) return;
        const base = windowPosition || { x: WINDOW_EDGE_GAP, y: WINDOW_EDGE_GAP };
        dragStateRef.current = { offsetX: event.clientX - base.x, offsetY: event.clientY - base.y };
        setWindowPosition(base);
        setIsDragging(true);
        event.preventDefault();
    };

    const handleResizeStart = (direction, event) => {
        if (event.button !== 0 || isDragging) return;
        const baseSize = windowSize || { width: WINDOW_DEFAULT_WIDTH, height: WINDOW_DEFAULT_HEIGHT };
        const basePos = windowPosition || { x: WINDOW_EDGE_GAP, y: WINDOW_EDGE_GAP };
        resizeStateRef.current = {
            direction,
            startX: event.clientX,
            startY: event.clientY,
            startLeft: basePos.x,
            startTop: basePos.y,
            startWidth: baseSize.width,
            startHeight: baseSize.height
        };
        setWindowSize(baseSize);
        setWindowPosition(basePos);
        setIsResizing(true);
        event.preventDefault();
        event.stopPropagation();
    };

    const handleSelectFiles = async (event) => {
        const selected = Array.from(event.target.files || []);
        event.target.value = '';
        if (selected.length === 0) return;

        const remain = MAX_ATTACHMENTS - attachments.length;
        if (remain <= 0) {
            setErrorMessage(`最多可上传 ${MAX_ATTACHMENTS} 个附件`);
            return;
        }

        setIsPreparingFiles(true);
        try {
            const parsed = await Promise.all(selected.slice(0, remain).map((file) => parseAttachment(file)));
            setAttachments((prev) => [...prev, ...parsed]);
            if (selected.length > remain) {
                setErrorMessage(`最多可上传 ${MAX_ATTACHMENTS} 个附件，超出部分已忽略`);
            } else {
                setErrorMessage('');
            }
        } finally {
            setIsPreparingFiles(false);
        }
    };

    const removeAttachment = (id) => setAttachments((prev) => prev.filter((item) => item.id !== id));

    const fetchWebSearchContext = async (query) => {
        const trimmed = String(query || '').trim();
        if (!trimmed) {
            return { context: '', results: [], provider: '', resolvedQuery: '' };
        }

        const response = await fetch(`${API_BASE_URL}/api/ai/web-search`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query: trimmed, limit: SEARCH_RESULT_LIMIT })
        });

        const raw = await response.text();
        let payload = null;
        try {
            payload = raw ? JSON.parse(raw) : null;
        } catch {
            payload = null;
        }

        if (!response.ok) {
            const detail = payload?.detail || payload?.message || raw || `HTTP ${response.status}`;
            throw new Error(detail);
        }

        const provider = String(payload?.provider || '').trim();
        const resolvedQuery = String(payload?.resolved_query || payload?.query || trimmed).trim();
        const resultsRaw = Array.isArray(payload?.results) ? payload.results.slice(0, SEARCH_RESULT_LIMIT) : [];
        const results = resultsRaw
            .map((item) => ({
                title: String(item?.title || '').trim(),
                url: String(item?.url || '').trim(),
                snippet: String(item?.snippet || '').trim()
            }))
            .filter((item) => item.url);

        if (results.length === 0) {
            return { context: '', results: [], provider, resolvedQuery };
        }

        const lines = results.map((item, index) => (
            `${index + 1}. ${item.title || 'Untitled'}\nURL: ${item.url}\nSummary: ${item.snippet || 'N/A'}`
        ));

        return {
            context: `[WEB_SEARCH_CONTEXT_START]\n${lines.join('\n\n')}\n[WEB_SEARCH_CONTEXT_END]`,
            results,
            provider,
            resolvedQuery
        };
    };

    const fetchNetworkTime = async () => {
        const response = await fetch(`${API_BASE_URL}/api/ai/network-time`, { method: 'GET' });
        const raw = await response.text();
        let payload = null;
        try {
            payload = raw ? JSON.parse(raw) : null;
        } catch {
            payload = null;
        }

        if (!response.ok) {
            const detail = payload?.detail || payload?.message || raw || `HTTP ${response.status}`;
            throw new Error(detail);
        }

        return payload || {};
    };

    const buildDateTimeAnswer = (timePayload, searchMeta) => {
        const networkIso = timePayload?.network_time?.local_iso || '';
        const systemIso = timePayload?.system_time?.local_iso || '';
        const finalIso = networkIso || systemIso;
        const formatted = formatTimeDisplay(finalIso) || finalIso || 'N/A';

        const parts = [`当前时间：${formatted}`];
        if (networkIso) {
            const source = String(timePayload?.network_time?.source || '').trim();
            parts.push(`联网校时来源：${source || 'HTTP Date Header'}`);
        } else {
            parts.push('联网校时暂不可用，已使用服务器系统时间。');
        }

        const resultCount = Array.isArray(searchMeta?.results) ? searchMeta.results.length : 0;
        if (resultCount > 0) {
            parts.push('本次已执行联网搜索，来源链接见下方“联网来源”。');
        }

        return parts.join('\n\n');
    };

    const sendMessage = async (presetQuestion) => {
        const text = String(presetQuestion ?? draft).trim();
        if (!text && readyAttachments.length === 0) return;
        if (isSending || isPreparingFiles) return;
        if (!String(apiKey || '').trim()) {
            setErrorMessage('未读取到 API Key。请先点击“保存配置”（或先“测试连接”，测试成功会自动保存）。');
            return;
        }

        const displayText = text || '请根据附件内容回答。';
        const attachmentContext = readyAttachments.slice(0, 3).map(buildAttachmentContext).join('\n\n');
        const dateTimeMode = webSearchEnabled && isDateTimeQuestion(displayText);

        let searchContext = '';
        let searchResults = [];
        let searchProvider = '';
        let searchResolvedQuery = '';
        if (webSearchEnabled && !dateTimeMode && displayText.trim()) {
            try {
                const searchPayload = await fetchWebSearchContext(displayText);
                searchContext = String(searchPayload?.context || '');
                searchResults = Array.isArray(searchPayload?.results) ? searchPayload.results : [];
                searchProvider = String(searchPayload?.provider || '');
                searchResolvedQuery = String(searchPayload?.resolvedQuery || '');
                if (searchResults.length === 0) {
                    setErrorMessage('联网搜索已开启，但本次没有返回可用网页结果。');
                }
            } catch (error) {
                const detail = error instanceof Error ? error.message : '联网搜索失败';
                setErrorMessage(`联网搜索不可用，已按普通模式继续：${detail}`);
            }
        }

        const apiContent = [displayText, attachmentContext, searchContext].filter(Boolean).join('\n\n');
        const userMessage = {
            role: 'user',
            content: displayText,
            apiContent,
            attachments: readyAttachments
        };

        const nextMessages = [...messages, userMessage];
        setMessages(nextMessages);
        setDraft('');
        setAttachments([]);
        setIsSending(true);

        try {
            const history = nextMessages.slice(-10).map((item) => ({
                role: item.role,
                content: String(item.apiContent || item.content || '')
            }));

            const promptParts = [String(systemPrompt || DEFAULT_AI_ASSISTANT_CONFIG.systemPrompt)];
            if (webSearchEnabled) {
                promptParts.push(
                    '如果消息中包含 [WEB_SEARCH_CONTEXT_START]... [WEB_SEARCH_CONTEXT_END]，必须优先依据这些内容回答。' +
                    '直接回答用户问题，不要输出“关于联网搜索参考的说明”或类似前置说明，不要编造内部系统时间。'
                );
            }
            if (webSearchEnabled) {
                promptParts.push('直接给出答案正文，不要输出“关于联网搜索参考的说明/教学友好提示”等前置段落，不要描述内部系统时间或内部规则。');
            }
            const finalPrompt = promptParts.join('\n');

            if (dateTimeMode) {
                try {
                    const timePayload = await fetchNetworkTime();
                    const deterministicAnswer = buildDateTimeAnswer(timePayload, { results: [] });
                    setMessages((prev) => [...prev, {
                        role: 'assistant',
                        content: deterministicAnswer,
                        searchResults: [],
                        searchProvider: '',
                        searchResolvedQuery: ''
                    }]);
                    setErrorMessage('');
                    return;
                } catch (timeError) {
                    const detail = timeError instanceof Error ? timeError.message : '联网校时失败';
                    setErrorMessage(`联网校时失败，已改用模型回答：${detail}`);
                }
            }

            const response = await fetch(`${normalizedBaseUrl}/chat/completions`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    Authorization: `Bearer ${String(apiKey).trim()}`
                },
                body: JSON.stringify({
                    model: currentModel,
                    stream: false,
                    messages: [{ role: 'system', content: finalPrompt }, ...history]
                })
            });

            const raw = await response.text();
            let result = null;
            try {
                result = raw ? JSON.parse(raw) : null;
            } catch {
                result = null;
            }

            if (!response.ok) {
                const detail = result?.error?.message || result?.message || raw || `HTTP ${response.status}`;
                throw new Error(detail);
            }

            const answerRaw = result?.choices?.[0]?.message?.content?.trim();
            if (!answerRaw) {
                throw new Error('模型没有返回有效内容');
            }

            setMessages((prev) => [...prev, {
                role: 'assistant',
                content: sanitizeAssistantText(answerRaw),
                searchResults: webSearchEnabled ? searchResults : [],
                searchProvider: webSearchEnabled ? searchProvider : '',
                searchResolvedQuery: webSearchEnabled ? searchResolvedQuery : ''
            }]);
            if (!webSearchEnabled || searchResults.length > 0 || searchContext) {
                setErrorMessage('');
            }
        } catch (error) {
            const detail = error instanceof Error ? error.message : '请求失败，请稍后重试';
            setErrorMessage(detail);
            setMessages((prev) => [...prev, { role: 'assistant', content: `抱歉，请求失败：${detail}` }]);
        } finally {
            setIsSending(false);
        }
    };

    const onInputKeyDown = (event) => {
        if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            sendMessage();
        }
    };

    const size = windowSize || { width: WINDOW_DEFAULT_WIDTH, height: WINDOW_DEFAULT_HEIGHT };
    const position = windowPosition || { x: WINDOW_EDGE_GAP, y: WINDOW_EDGE_GAP };

    return (
        <div className="floating-ai-shell">
            {!isOpen && (
                <button className="floating-ai-trigger" type="button" onClick={() => setIsOpen(true)} aria-label="打开AI助手">
                    <img src="/fit-logo-from-user.jpg" alt="福州理工学院校徽" />
                    <span>AI助理</span>
                </button>
            )}

            {isOpen && (
                <section
                    className={`floating-ai-window ${isResizing ? 'resizing' : ''}`}
                    style={{
                        left: `${position.x}px`,
                        top: `${position.y}px`,
                        width: `${size.width}px`,
                        height: `${size.height}px`
                    }}
                    aria-label="AI助手窗口"
                >
                    <header className={`floating-ai-header ${isDragging ? 'dragging' : ''}`} onPointerDown={handleDragStart}>
                        <div className="floating-ai-title">
                            <img src="/fit-logo-from-user.jpg" alt="福州理工学院校徽" />
                            <div>
                                <strong>福州理工学院 AI 助手</strong>
                                <p>AI编程实践教学平台小助手</p>
                            </div>
                        </div>
                        <div className="floating-ai-actions">
                            <button type="button" onClick={() => setIsOpen(false)}>关闭</button>
                        </div>
                    </header>

                    <div className="floating-ai-hero">
                        <h3>你好，我是福州理工学院 AI 助手</h3>
                        <div className="floating-ai-quick-list">
                            {QUICK_QUESTIONS.map((question) => (
                                <button
                                    key={question}
                                    type="button"
                                    onClick={() => sendMessage(question)}
                                    disabled={isSending || isPreparingFiles}
                                >
                                    {question}
                                </button>
                            ))}
                        </div>
                    </div>

                    <div className="floating-ai-messages">
                        {messages.map((message, index) => (
                            <article key={`${message.role}-${index}`} className={`floating-ai-message ${message.role}`}>
                                <div>
                                    {renderMessageContent(message.content)}
                                    {message.role === 'user' && Array.isArray(message.attachments) && message.attachments.length > 0 ? (
                                        <div className="floating-ai-message-files">
                                            {message.attachments.map((item) => (
                                                <span key={item.id}>
                                                    {item.kind === 'image' ? '图片' : '附件'}：{item.name}
                                                </span>
                                            ))}
                                        </div>
                                    ) : null}
                                    {message.role === 'assistant' && Array.isArray(message.searchResults) && message.searchResults.length > 0 ? (
                                        <div className="floating-ai-search-sources">
                                            <div className="floating-ai-search-title">
                                                联网来源
                                                {message.searchProvider ? `（${message.searchProvider}）` : ''}
                                            </div>
                                            {message.searchResolvedQuery ? (
                                                <p className="floating-ai-search-query">检索词：{message.searchResolvedQuery}</p>
                                            ) : null}
                                            <ul>
                                                {message.searchResults.map((item, sourceIndex) => (
                                                    <li key={`${item.url}-${sourceIndex}`}>
                                                        <a href={item.url} target="_blank" rel="noreferrer">
                                                            {item.title || item.url}
                                                        </a>
                                                    </li>
                                                ))}
                                            </ul>
                                        </div>
                                    ) : null}
                                </div>
                            </article>
                        ))}
                        {isSending && (
                            <article className="floating-ai-message assistant">
                                <div><p>正在生成回复...</p></div>
                            </article>
                        )}
                        <div ref={messageEndRef} />
                    </div>

                    <footer className="floating-ai-input-wrap">
                        <div className="floating-ai-toolbar">
                            <label className="floating-ai-think-toggle">
                                <input
                                    type="checkbox"
                                    checked={deepThinking}
                                    onChange={(event) => setDeepThinking(event.target.checked)}
                                    disabled={isSending}
                                />
                                <span>深度思考</span>
                            </label>

                            <span className="floating-ai-model-tag">当前模型：{currentModel}</span>

                            <label className="floating-ai-think-toggle" title="需要后端可用网络才能返回实时搜索结果">
                                <input
                                    type="checkbox"
                                    checked={webSearchEnabled}
                                    onChange={(event) => setWebSearchEnabled(event.target.checked)}
                                    disabled={isSending}
                                />
                                <span>联网搜索(实验)</span>
                            </label>

                            <input
                                ref={fileInputRef}
                                type="file"
                                multiple
                                className="floating-ai-file-input"
                                accept="image/*,.txt,.md,.markdown,.json,.js,.jsx,.ts,.tsx,.py,.java,.c,.cpp,.h,.hpp,.css,.html,.xml,.yaml,.yml,.sql,.csv,.log,.ipynb,.pdf,.doc,.docx,.xlsx,.xls"
                                onChange={handleSelectFiles}
                            />
                            <button
                                type="button"
                                className="secondary"
                                onClick={() => fileInputRef.current?.click()}
                                disabled={isSending || isPreparingFiles}
                            >
                                {isPreparingFiles ? '处理中...' : '上传文件/图片'}
                            </button>
                        </div>

                        {attachments.length > 0 ? (
                            <div className="floating-ai-upload-list">
                                {attachments.map((item) => (
                                    <div key={item.id} className={`floating-ai-upload-item ${item.status === 'error' ? 'error' : ''}`}>
                                        {item.kind === 'image' && item.previewUrl ? (
                                            <button
                                                type="button"
                                                className="floating-ai-thumb-btn"
                                                onClick={() => setPreviewImageUrl(item.previewUrl)}
                                                title="查看大图"
                                            >
                                                <img src={item.previewUrl} alt={item.name} />
                                            </button>
                                        ) : (
                                            <div className="floating-ai-file-icon">{kindLabel(item.kind)}</div>
                                        )}

                                        <div className="floating-ai-upload-meta">
                                            <div className="floating-ai-upload-name" title={item.name}>{item.name}</div>
                                            <div className="floating-ai-upload-info">
                                                {kindLabel(item.kind)} · {formatFileSize(item.size)}
                                            </div>
                                            {item.status === 'error' ? (
                                                <div className="floating-ai-upload-error">{item.error}</div>
                                            ) : item.extractedText ? (
                                                <div className="floating-ai-upload-snippet">
                                                    {String(item.extractedText).replace(/\s+/g, ' ').slice(0, 120)}
                                                </div>
                                            ) : null}
                                        </div>

                                        <button type="button" className="floating-ai-remove-btn" onClick={() => removeAttachment(item.id)}>
                                            移除
                                        </button>
                                    </div>
                                ))}
                            </div>
                        ) : null}

                        <textarea
                            value={draft}
                            onChange={(event) => setDraft(event.target.value)}
                            onKeyDown={onInputKeyDown}
                            placeholder="请输入问题，Shift + Enter 换行"
                            rows={3}
                            disabled={isSending || isPreparingFiles}
                        />
                        <button
                            type="button"
                            className="floating-ai-send-btn"
                            onClick={() => sendMessage()}
                            disabled={isSending || isPreparingFiles || (!draft.trim() && readyAttachments.length === 0)}
                        >
                            发送
                        </button>
                        {errorMessage && <p className="floating-ai-error">{errorMessage}</p>}
                    </footer>

                    <div className="floating-ai-resize-handle n" onPointerDown={(event) => handleResizeStart('n', event)} />
                    <div className="floating-ai-resize-handle e" onPointerDown={(event) => handleResizeStart('e', event)} />
                    <div className="floating-ai-resize-handle s" onPointerDown={(event) => handleResizeStart('s', event)} />
                    <div className="floating-ai-resize-handle w" onPointerDown={(event) => handleResizeStart('w', event)} />
                    <div className="floating-ai-resize-handle ne" onPointerDown={(event) => handleResizeStart('ne', event)} />
                    <div className="floating-ai-resize-handle se" onPointerDown={(event) => handleResizeStart('se', event)} />
                    <div className="floating-ai-resize-handle sw" onPointerDown={(event) => handleResizeStart('sw', event)} />
                    <div className="floating-ai-resize-handle nw" onPointerDown={(event) => handleResizeStart('nw', event)} />
                </section>
            )}

            {previewImageUrl ? (
                <div className="floating-ai-image-preview-mask" onClick={() => setPreviewImageUrl('')}>
                    <div className="floating-ai-image-preview-dialog" onClick={(event) => event.stopPropagation()}>
                        <button type="button" onClick={() => setPreviewImageUrl('')}>关闭</button>
                        <img src={previewImageUrl} alt="附件预览" />
                    </div>
                </div>
            ) : null}
        </div>
    );
}

export default FloatingAIAssistant;


