// 91Porn_ovo v1.0.8（URL 版，自用，不发布）
// 在 MakkaPakka 的 91Porn_ovo 1.0.2 基础上修复，保留原版全部功能：
// 关键词搜索、7 个分类（当前最热/91原创/高清/10分钟以上/收藏最多/最近加精/本月最热）、
// 页码、基础 URL、预览、时长、添加时间、简介、相关推荐。
// 修复内容：
// ① 播放修复：requiresWebView: true + 完整浏览器 UA/Referer（站方 Cloudflare 验证会拦原生请求）；
// ② 标题修复：网站改了列表结构，.video-title 找不到了；实测每个条目只有一个链接，
//    链接文字是“角标 + 时长 + 标题”（如“91 00:21:47 [original] ……”），去掉前面的角标（91/HD）和时长就是标题；
// ③ 登录：登录页有图片验证码（4 位扭曲字符），模块无法自动登录；
//    要看 7 天内新视频、让全部分类都能播，需在参数里填登录后的 Cookie（见 Cookie 参数说明）。
// ④ v1.0.4：Cookie 参数兼容浏览器扩展复制出来的 Netscape cookies.txt 格式，直接粘进来就行，不用手动改。
// ⑤ v1.0.5：Cookie 已预填登录会话（勿外发；过期后重新导出再导入）。
// ⑥ v1.0.7：修播放“未有资源”——① 列表链接转成绝对地址（站内链接是相对地址 view_video.php?viewkey=…，
//    详情页拿相对地址取不到流）；② 按官方做法加 loadResource 流模块，起播时重新取流；
//    ③ 取不到流时改用游客身份重试一次（Cookie 过期不再直接报无资源，旧视频仍能播）；
//    ④ getList 参数为空时回退到已存 Cookie。
// ⑦ v1.0.8：loadDetail 返回的 type 由 'detail' 改为 'url'——官方模型里 loadDetail 应与列表项同一套
//    VideoItem（type 只能是 url / tmdb / douban / imdb / forward），'detail' 不是合法类型，
//    客户端认不出可播放项、报“未载入资源”；同时换成 2026-12-04 23:55 新导出的 Cookie。
// 注意：详情页 strencode2 解码串未能逐字核对（云端浏览器打不开源码视图、直连被 Cloudflare 拦），
// 但 1.1.0 版已实测能正常播放，解码写法保留并加了兜底；如个别视频播不了，反馈标题或链接再调。

var WidgetMetadata = {
    id: '91porn_makka',
    title: '91Porn_ovo',
    author: '𝙈𝙖𝙠𝙠𝙖𝙋𝙖𝙠𝙠𝙖',
    description: '91Porn 增加关键词搜索功能',
    version: '1.0.8',
    requiredVersion: '0.0.1',
    site: 'https://91porn.com',
    detailCacheDuration: 60,
    modules: [
        {
            id: '91porn.list',
            title: '91Porn',
            description: '91Porn',
            cacheDuration: 0,
            requiresWebView: true,
            functionName: 'getList',
            params: [
                {
                    name: 'keywords',
                    title: '关键词搜索',
                    description: '输入关键词进行搜索，此项优先于分类',
                    type: 'input',
                    value: ''
                },
                {
                    name: 'sort_by',
                    title: '分类',
                    description: '如果未输入关键词，则按此分类浏览',
                    type: 'enumeration',
                    value: 'mf',
                    enumOptions: [
                        { value: 'hot', title: '当前最热' },
                        { value: 'ori', title: '91原创' },
                        { value: 'hd', title: '高清' },
                        { value: 'long', title: '10分钟以上' },
                        { value: 'mf', title: '收藏最多' },
                        { value: 'rf', title: '最近加精' },
                        { value: 'top', title: '本月最热' }
                    ]
                },
                {
                    name: 'page',
                    title: '页码',
                    type: 'page',
                    value: '1'
                },
                {
                    name: 'cookie',
                    title: 'Cookie（登录后填）',
                    description: '登录 Cookie，粘贴后全部分类都能看新视频；不填只能播 7 天以上的视频',
                    type: 'input',
                    value: ''
                },
                {
                    name: 'base_url',
                    title: '基础 URL',
                    type: 'input',
                    value: 'https://91porn.com'
                }
            ]
        },
        {
            id: 'loadResource',
            title: '加载资源',
            functionName: 'loadResource',
            type: 'stream',
            cacheDuration: 0,
            params: []
        }
    ]
};

const DEFAULT_BASE_URL = 'https://91porn.com';

// 站内链接常是相对地址（view_video.php?viewkey=… 或 /view_video.php?…），
// 详情页与取流必须用绝对地址，这里统一转成绝对地址；本身已是绝对地址的不动。
function toAbsoluteUrl(href, baseUrl) {
    href = String(href || '').trim();
    if (!href) return '';
    if (/^https?:\/\//i.test(href)) return href;
    if (href.indexOf('//') === 0) return 'https:' + href;
    const base = String(baseUrl || DEFAULT_BASE_URL).replace(/\/$/, '');
    if (href.charAt(0) === '/') return base + href;
    return base + '/' + href;
}
const BROWSER_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1';

function buildHeaders(cookie) {
    const headers = {
        'User-Agent': BROWSER_UA,
        'Referer': 'https://91porn.com/',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.7'
    };
    if (cookie && cookie.trim() !== '') headers['Cookie'] = cookie.trim();
    return headers;
}

async function saveCookie(cookie) {
    try {
        if (cookie && Widget.storage && Widget.storage.set) await Widget.storage.set('cookie', cookie);
    } catch (e) {}
}

async function readCookie() {
    try {
        if (Widget.storage && Widget.storage.get) return await Widget.storage.get('cookie') || '';
    } catch (e) {}
    return '';
}

// 兼容两种粘贴格式：
// ① 浏览器扩展复制出来的 Netscape cookies.txt（每行：域名 是否子域 路径 是否安全 过期时间 名字 值，以 Tab 分隔）
// ② 直接的 Cookie 请求头格式（name=value; name=value）
function normalizeCookie(input) {
    const text = String(input || '').trim();
    if (!text) return '';
    if (text.indexOf('\n') === -1 && text.indexOf('\t') === -1) return text;
    const pairs = [];
    const seen = new Set();
    text.split(/\r?\n/).forEach((line) => {
        line = line.trim();
        if (!line || line.startsWith('#')) return;
        const parts = line.split('\t');
        if (parts.length >= 7) {
            if (!seen.has(parts[5])) { seen.add(parts[5]); pairs.push(parts[5] + '=' + parts[6]); }
        } else if (line.indexOf('=') !== -1) {
            const name = line.split('=')[0].trim();
            if (!seen.has(name)) { seen.add(name); pairs.push(line); }
        }
    });
    return pairs.join('; ');
}

function isChallengePage(data) {
    const text = String(data || '');
    return text.includes('Just a moment') || text.includes('challenges.cloudflare.com') || text.includes('Attention Required');
}

async function fetchRaw(url, cookie) {
    const resp = await Widget.http.get(url, { headers: buildHeaders(cookie) });
    const status = resp ? resp.statusCode : 0;
    const data = resp ? resp.data : '';
    console.log('[91Porn] GET', url, 'status:', status, 'len:', String(data || '').length);
    if (status !== 200) throw new Error('请求失败，状态码 ' + status + '（可能是验证拦截）');
    if (isChallengePage(data)) throw new Error('遇到 Cloudflare 验证：请在模块参数里填 Cookie，或切换网络线路后重试');
    return data;
}

// 链接文字结构：[HD] [91] 时长 标题 —— 去掉前面的角标和时长，剩下就是标题
function cleanTitle(rawText) {
    let t = String(rawText || '').replace(/\s+/g, ' ').trim();
    t = t.replace(/^(?:(?:HD|91)\s+){0,2}(?:\d{1,2}:\d{2}(?::\d{2})?\s+)?/, '').trim();
    // 极少数情况下标题会在 DOM 里重复出现一次，去掉完全重复的后一半
    const n = t.length;
    if (n > 4 && n % 2 === 0 && t.slice(0, n / 2) === t.slice(n / 2)) t = t.slice(0, n / 2);
    return t;
}

function parseListArticle($, baseUrl) {
    const items = [];
    $('article').each((_, article) => {
        const $article = $(article);
        const $a = $article.find('a[href*="view_video.php"]').first();
        const link = toAbsoluteUrl($a.attr('href'), baseUrl);
        if (!link) return;
        const rawText = $a.text() || '';
        const title = cleanTitle(rawText);
        if (!title) return;
        const durMatch = rawText.match(/(\d{1,2}:\d{2}(?::\d{2})?)/);
        const $img = $article.find('img').first();
        const backdropPath = $img.attr('src') || '';
        const result = {
            id: link,
            type: 'url',
            mediaType: 'movie',
            link: link,
            title: title,
            backdropPath: backdropPath
        };
        if (durMatch) result.durationText = durMatch[1];
        try {
            const videoID = backdropPath ? backdropPath.split('/').pop().split('.').shift() : null;
            if (videoID) result.previewUrl = `https://vthumb.killcovid2021.com/thumb/${videoID}.mp4`;
        } catch (e) {}
        try {
            const infoText = $article.text();
            const m = infoText.match(/添加时间\s*(\S+)/) || infoText.match(/Added:\s*(\d+\s*[a-z]+)/i);
            if (m) result.releaseDate = m[1].trim();
        } catch (e) {}
        items.push(result);
    });
    return items;
}

// 原版解析（兜底）：.videos-text-align + .video-title
function parseListLegacy($, baseUrl) {
    const list = Array.from($('.videos-text-align')).map((el) => {
        const $el = $(el);
        if ($el.closest('.col-lg-8').length > 0) return null; // 跳过蜜罐
        const link = toAbsoluteUrl($el.find('a').attr('href'), baseUrl);
        if (!link) return null;
        const backdropPath = $el.find('.img-responsive').attr('src');
        const result = {
            id: link,
            type: 'url',
            mediaType: 'movie',
            link: link,
            title: $el.find('.video-title').text().trim(),
            backdropPath: backdropPath
        };
        try { result.durationText = $el.find('.duration').text().trim(); } catch (e) {}
        try {
            const videoID = backdropPath ? backdropPath.split('/').pop().split('.').shift() : null;
            if (videoID) result.previewUrl = `https://vthumb.killcovid2021.com/thumb/${videoID}.mp4`;
        } catch (e) {}
        try {
            const addTimeEl = $el.find('.info').filter((_, el) => $(el).text().includes('添加时间'));
            const nextSibling = addTimeEl[0] ? addTimeEl[0].nextSibling : null;
            const addTime = nextSibling && 'textContent' in nextSibling ? nextSibling.textContent : null;
            if (addTime && typeof addTime === 'string') result.releaseDate = addTime.trim();
        } catch (e) {}
        return result;
    });
    return list.filter(Boolean);
}

async function getList(params) {
    params = params || {};
    const keywords = (params.keywords || '').trim();
    const sortBy = params.sort_by || 'mf';
    const page = params.page || 1;
    const baseUrl = (params.base_url || DEFAULT_BASE_URL).replace(/\/$/, '');
    // 参数为空时用已存的 Cookie（导入后第一次列表可能不带参数值）
    const cookie = normalizeCookie(params.cookie || '') || await readCookie();
    await saveCookie(cookie);

    let url;
    if (keywords !== '') {
        url = `${baseUrl}/v.php?viewtype=basic&page=${page}&keywords=${encodeURIComponent(keywords)}`;
    } else {
        url = `${baseUrl}/v.php?category=${sortBy}&viewtype=basic&page=${page}`;
    }

    const data = await fetchRaw(url, cookie);
    const $ = Widget.html.load(data);
    let list = parseListArticle($, baseUrl);
    if (list.length === 0) {
        console.log('[91Porn] article 解析 0 条，尝试原版选择器');
        list = parseListLegacy($, baseUrl);
    }
    console.log('[91Porn] 解析到', list.length, '条');
    if (list.length === 0 && keywords === '') throw new Error('未解析到视频：可能遇到验证，或站方改版（先在参数里填 Cookie 再试）');
    return list;
}

function extractVideoUrl($, rawHtml) {
    // 方法 1：原版写法，#player_one 里的 strencode2("...")
    try {
        const script = $('#player_one').find('script').text();
        const m = script.match(/strencode2\("(.*?)"\)/);
        if (m && m[1]) {
            const $source = Widget.html.load(decodeURIComponent(m[1]));
            const src = $source('source').attr('src');
            if (src) return src;
        }
    } catch (e) {}
    // 方法 2：全页搜索 strencode2("...")
    try {
        const m = rawHtml.match(/strencode2\("(.*?)"\)/);
        if (m && m[1]) {
            const $source = Widget.html.load(decodeURIComponent(m[1]));
            const src = $source('source').attr('src');
            if (src) return src;
        }
    } catch (e) {}
    // 方法 3：页面里直接找 <source src="...">
    try {
        const m = rawHtml.match(/<source[^>]+src=["']([^"']+)["']/i);
        if (m && m[1]) return m[1];
    } catch (e) {}
    return null;
}

// 取流（供 loadDetail 与 loadResource 共用）：先用 Cookie 取，取不到流再改用游客身份重试一次。
// Cookie 过期时页面可能异常、无播放器，游客重试能让 7 天以上的旧视频仍可播。
async function fetchVideoUrl(link, cookie) {
    const rawHtml = await fetchRaw(link, cookie);
    const $ = Widget.html.load(rawHtml);
    let videoUrl = extractVideoUrl($, rawHtml);
    if (!videoUrl && cookie) {
        const guestHtml = await fetchRaw(link, '');
        const $guest = Widget.html.load(guestHtml);
        videoUrl = extractVideoUrl($guest, guestHtml);
    }
    return { videoUrl: videoUrl, html: rawHtml, $: $ };
}

async function loadDetail(url) {
    try {
        url = toAbsoluteUrl(url, DEFAULT_BASE_URL);
        const cookie = await readCookie();
        const fetched = await fetchVideoUrl(url, cookie);
        const $ = fetched.$;
        const videoUrl = fetched.videoUrl;
        const result = {
            id: url,
            type: 'url',
            mediaType: 'movie',
            link: url,
            title: $('#videodetails h4').first().text().trim(),
            backdropPath: $('#player_one').attr('poster')
        };
        // 有流就带上（详情页可直接播）；没流也不抛错，留给起播时的 loadResource 再取一次，
        // 否则详情页打不开、连按播放的机会都没有。
        if (videoUrl) result.videoUrl = videoUrl;
        try {
            const duration = $('#useraction').find('.info').filter((_, el) => $(el).text().includes('时长')).find('.video-info-span').text().trim();
            if (duration) result.durationText = duration;
        } catch (e) {}
        try {
            const releaseDate = $('.title-yakov').eq(0).text();
            if (releaseDate) result.releaseDate = releaseDate;
        } catch (e) {}
        try {
            const description = Widget.html.load($('#v_desc').html().replace(/<br\s*\/?>/g, '\n')).text();
            if (description) result.description = description;
        } catch (e) {}
        try {
            result.childItems = Array.from($('.well')).map((el) => {
                const $el = $(el);
                const link = toAbsoluteUrl($el.find('a').attr('href'), DEFAULT_BASE_URL);
                if (!link) return null;
                return {
                    id: link,
                    type: 'url',
                    mediaType: 'movie',
                    link: link,
                    title: $el.find('.video-title').text().trim(),
                    durationText: $el.find('.duration').text().trim(),
                    backdropPath: $el.find('.img-responsive').attr('src')
                };
            }).filter(Boolean);
        } catch (e) {}
        return result;
    } catch (error) {
        console.error('视频详情加载失败', error);
        throw error;
    }
}

// 起播时由客户端调用（官方推荐做法：动态取流放这里，不要只依赖 loadDetail 的 videoUrl）。
// 每次起播都重新取一次流，Cookie 过期时自动降级为游客身份重试。
async function loadResource(params) {
    params = params || {};
    const link = toAbsoluteUrl(params.link || params.id || '', DEFAULT_BASE_URL);
    if (!link) throw new Error('没有可播放的链接');
    const cookie = await readCookie();
    const fetched = await fetchVideoUrl(link, cookie);
    const videoUrl = fetched.videoUrl;
    if (!videoUrl) throw new Error('未找到视频资源（可能是 7 天内新视频，游客无法播放；登录 Cookie 可能已过期，重新导出再填）');
    return [{
        name: '91Porn',
        url: videoUrl,
        customHeaders: buildHeaders(cookie),
        playerType: 'app'
    }];
}
