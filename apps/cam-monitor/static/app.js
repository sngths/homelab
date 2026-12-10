/* 家庭看护 AI 监控前端（纯 ES5，兼容桌面、iPhone 与老款 iPad Safari） */
var curCfg = null;
var curPresets = {};
var curDays = [];
var selectedDay = '';
var activeTab = 'overview';
var activeFilter = 'all';
var allEvents = [];
var openEditors = {};
var openPreviews = {};
var renderedCamKeySig = '';

var ACT_MAP = {
  empty: '无人',
  adult_with_child: '大人陪娃',
  eating_feeding: '吃饭/喂饭',
  toddler_playing_alone: '宝宝独自玩耍',
  adult_chores: '大人做家务',
  resting: '休息/看电视',
  toddler_sleeping: '宝宝安静睡觉',
  toddler_awake_moving: '宝宝醒来活动',
  toddler_near_edge: '宝宝靠近床沿/下床',
  adult_soothing: '大人哄睡/陪护',
  adult_tidying: '大人整理/休息'
};

var NOUL_LABELS = {
  toddler_present: '👶 宝宝在场',
  adult_present: '👵 大人看护',
  toddler_sleeping: '💤 宝宝睡觉',
  toddler_alone: '⚠️ 宝宝独自',
  bed_edge_risk: '🛏️ 床沿风险',
  door_or_fridge_open: '🚪 冰箱/门敞开',
  fridge_or_door_open: '🚪 冰箱/门敞开',
  safety_alert: '🚨 安全告警'
};

function api(method, url, body, cb) {
  var xhr = new XMLHttpRequest();
  xhr.open(method, url, true);
  if (body !== null) {
    xhr.setRequestHeader('Content-Type', 'application/json');
  }
  xhr.onreadystatechange = function () {
    if (xhr.readyState !== 4) return;
    if (xhr.status === 401) {
      location.href = '/login';
      return;
    }
    var data = null;
    try { data = JSON.parse(xhr.responseText); } catch (e) {}
    cb(xhr.status, data, xhr.responseText);
  };
  xhr.send(body !== null ? JSON.stringify(body) : null);
}

function showMsg(txt, isErr) {
  var el = document.getElementById('msgBox');
  if (!el) return;
  el.style.color = isErr ? '#fca5a5' : '#86efac';
  el.innerHTML = esc(txt);
}

function esc(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function fmtTime(ts) {
  var d = new Date(ts * 1000);
  var p = function (n) { return n < 10 ? '0' + n : '' + n; };
  return (d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

function fmtDur(min) {
  var m = parseInt(min || 0, 10);
  if (m < 60) return m + ' 分钟';
  var h = Math.floor(m / 60);
  var r = m % 60;
  return h + ' 小时 ' + (r ? r + ' 分' : '');
}

function switchTab(name) {
  activeTab = name;
  var panes = {
    overview: ['tabOverview', 'tabBtnOverview'],
    timeline: ['tabTimeline', 'tabBtnTimeline'],
    events: ['tabEvents', 'tabBtnEvents']
  };
  for (var k in panes) {
    document.getElementById(panes[k][0]).className = 'tab-pane' + (k === name ? ' active' : '');
    document.getElementById(panes[k][1]).className = 'tab-btn' + (k === name ? ' active' : '');
  }
  if (name === 'timeline') {
    loadTimelineAndSummary();
  } else if (name === 'events') {
    loadEvents();
  }
}

function getRoomLabel(stream) {
  if (curCfg && curCfg.rooms && curCfg.rooms[stream] && curCfg.rooms[stream].label) {
    return curCfg.rooms[stream].label;
  }
  return stream;
}

function syncDaySelects(days) {
  if (!days || !days.length) return;
  curDays = days;
  if (!selectedDay || days.indexOf(selectedDay) === -1) {
    selectedDay = days[0];
  }
  var sel = document.getElementById('selDay');
  var evSel = document.getElementById('evDaySel');
  var prevEvDay = evSel.value;

  var html1 = '';
  var html2 = '<option value="">全部日期</option>';
  for (var i = 0; i < days.length; i++) {
    html1 += '<option value="' + esc(days[i]) + '"' + (days[i] === selectedDay ? ' selected' : '') + '>' + esc(days[i]) + (i === 0 ? ' (今日)' : '') + '</option>';
    html2 += '<option value="' + esc(days[i]) + '"' + (days[i] === prevEvDay ? ' selected' : '') + '>' + esc(days[i]) + '</option>';
  }
  sel.innerHTML = html1;
  evSel.innerHTML = html2;
}

function refreshPreviewImg(stream) {
  if (!openPreviews[stream]) return;
  var img = document.getElementById('prevImg_' + stream);
  if (!img) return;
  // 离屏预加载，加载成功后再无缝替换，避免画面闪烁或消失
  var pre = new Image();
  pre.onload = function () {
    if (openPreviews[stream]) {
      img.src = pre.src;
    }
  };
  pre.src = '/api/frame?stream=' + encodeURIComponent(stream) + '&t=' + Date.now();
}

function renderCamCards(avail, camsRt, forceRebuild) {
  var rooms = (curCfg && curCfg.rooms) ? curCfg.rooms : {};
  var keys = [];
  for (var k in rooms) { keys.push(k); }
  for (var i = 0; i < avail.length; i++) {
    if (keys.indexOf(avail[i]) === -1) keys.push(avail[i]);
  }
  if (!keys.length) {
    renderedCamKeySig = '';
    document.getElementById('camGrid').innerHTML = '<div class="empty">暂未检测到 go2rtc 摄像头流</div>';
    return;
  }

  var sig = keys.join(',');
  // 如果摄像头列表没变且不强制重建，就地更新状态点与文字，绝不销毁正在显示的预览图与编辑框
  if (!forceRebuild && sig === renderedCamKeySig && document.getElementById('camMeta_' + keys[0])) {
    for (var u = 0; u < keys.length; u++) {
      var us = keys[u];
      var urcfg = rooms[us] || { label: us, preset: 'general', enabled: true, motion_pct: 2.5, cooldown_sec: 20, questions: {} };
      var urt = camsRt[us] || {};
      var uonline = avail.indexOf(us) !== -1;
      var udotCls = 'dot ' + (uonline ? (urt.last_error ? 'err' : 'ok') : '');
      var ustTxt = !uonline ? '离线' : (!urcfg.enabled || !curCfg.enabled ? '已暂停' : (urt.analyzing ? 'AI 判断中...' : '实时监控中 · 变动 ' + (urt.last_diff_pct || 0) + '%'));
      if (urt.last_error) ustTxt += ' · ' + urt.last_error;
      var upreName = curPresets[urcfg.preset] || urcfg.preset || '自定义';
      var uqCnt = 0;
      if (urcfg.questions) { for (var uqk in urcfg.questions) uqCnt++; }

      var dotEl = document.getElementById('camDot_' + us);
      var metaEl = document.getElementById('camMeta_' + us);
      var chkEl = document.getElementById('camChk_' + us);
      var lblEl = document.getElementById('camTitle_' + us);
      if (dotEl) dotEl.className = udotCls;
      if (metaEl) metaEl.innerHTML = esc(ustTxt) + '<br>模板: ' + esc(upreName) + '（' + uqCnt + ' 项判断）· 灵敏度 ' + urcfg.motion_pct + '% · 冷却 ' + urcfg.cooldown_sec + 's';
      if (chkEl) chkEl.checked = !!urcfg.enabled;
      if (lblEl) lblEl.innerHTML = esc(urcfg.label || us);
    }
    return;
  }

  renderedCamKeySig = sig;
  var html = '';
  var filterHtml = '';
  for (var j = 0; j < keys.length; j++) {
    var s = keys[j];
    var rcfg = rooms[s] || { label: s, preset: 'general', enabled: true, poll_sec: 3, motion_pct: 2.5, cooldown_sec: 20, questions: {} };
    var rt = camsRt[s] || {};
    var online = avail.indexOf(s) !== -1;
    var dotCls = online ? (rt.last_error ? 'err' : 'ok') : '';
    var stTxt = !online ? '离线' : (!rcfg.enabled || !curCfg.enabled ? '已暂停' : (rt.analyzing ? 'AI 判断中...' : '实时监控中 · 变动 ' + (rt.last_diff_pct || 0) + '%'));
    if (rt.last_error) stTxt += ' · ' + rt.last_error;

    var presetName = curPresets[rcfg.preset] || rcfg.preset || '自定义';
    var qCount = 0;
    if (rcfg.questions) { for (var qk in rcfg.questions) qCount++; }
    var editorOpen = !!openEditors[s];
    var prevOpen = !!openPreviews[s];

    var presetOpts = '';
    for (var pk in curPresets) {
      presetOpts += '<option value="' + esc(pk) + '"' + (pk === rcfg.preset ? ' selected' : '') + '>' + esc(curPresets[pk]) + '</option>';
    }

    html += '<div class="cam-box">'
      + '<div class="cam-head">'
      + '<div class="cam-name"><span id="camDot_' + esc(s) + '" class="dot ' + dotCls + '"></span><span id="camTitle_' + esc(s) + '">' + esc(rcfg.label || s) + '</span> <span style="font-size:12px;color:#64748b;font-weight:400">(' + esc(s) + ')</span></div>'
      + '<label style="font-size:12px;color:#cbd5e1;cursor:pointer"><input id="camChk_' + esc(s) + '" type="checkbox" ' + (rcfg.enabled ? 'checked' : '') + ' onchange="toggleRoom(\'' + esc(s) + '\',this.checked)"> 启用</label>'
      + '</div>'
      + '<div id="camMeta_' + esc(s) + '" class="cam-meta">' + esc(stTxt) + '<br>模板: ' + esc(presetName) + '（' + qCount + ' 项判断）· 灵敏度 ' + rcfg.motion_pct + '% · 冷却 ' + rcfg.cooldown_sec + 's</div>'
      + '<div class="cam-actions">'
      + '<button class="btn primary sm" onclick="analyzeNow(\'' + esc(s) + '\',this)">立即抓拍</button>'
      + '<button id="prevBtn_' + esc(s) + '" class="btn sm" onclick="togglePreview(\'' + esc(s) + '\')">' + (prevOpen ? '收起画面' : '预览实时帧') + '</button>'
      + '<button id="editBtn_' + esc(s) + '" class="btn sm" onclick="toggleRoomEditor(\'' + esc(s) + '\')">' + (editorOpen ? '收起规则' : '⚙️ 分房规则') + '</button>'
      + '</div>'
      + '<div class="cam-preview" id="prev_' + esc(s) + '" style="display:' + (prevOpen ? 'block' : 'none') + '">'
      + '<img id="prevImg_' + esc(s) + '" alt="实时画面">'
      + '</div>'
      + '<div class="room-editor" id="edit_' + esc(s) + '" style="display:' + (editorOpen ? 'block' : 'none') + '">'
      + '<div class="row" style="margin-bottom:6px">'
      + '<label class="field">房间名: <input id="rlbl_' + esc(s) + '" type="text" style="width:90px" value="' + esc(rcfg.label || s) + '"></label>'
      + '<label class="field">灵敏度(%): <input id="rmot_' + esc(s) + '" type="number" step="0.5" min="0.2" max="80" value="' + rcfg.motion_pct + '"></label>'
      + '<label class="field">冷却(秒): <input id="rcd_' + esc(s) + '" type="number" min="5" max="3600" value="' + rcfg.cooldown_sec + '"></label>'
      + '</div>'
      + '<div class="row">'
      + '<label class="field">快捷套用模板: <select id="rpre_' + esc(s) + '">' + presetOpts + '</select></label>'
      + '<button class="btn amber sm" onclick="applyRoomPreset(\'' + esc(s) + '\')">重置为所选模板</button>'
      + '</div>'
      + '<textarea id="rq_' + esc(s) + '">' + esc(JSON.stringify(rcfg.questions || {}, null, 2)) + '</textarea>'
      + '<div class="row" style="margin-top:8px">'
      + '<button class="btn primary sm" onclick="saveRoomCfg(\'' + esc(s) + '\')">保存该房间规则</button>'
      + '</div>'
      + '</div>'
      + '</div>';

    filterHtml += '<button class="fbtn' + (activeFilter === 'cam:' + s ? ' active' : '') + '" data-f="cam:' + esc(s) + '" onclick="setFilter(\'cam:' + esc(s) + '\')">' + esc(rcfg.label || s) + '</button>';
  }
  document.getElementById('camGrid').innerHTML = html;
  document.getElementById('camFilterBtns').innerHTML = filterHtml;
  for (var p = 0; p < keys.length; p++) {
    if (openPreviews[keys[p]]) refreshPreviewImg(keys[p]);
  }
}

function loadStatus() {
  api('GET', '/api/status', null, function (st, d) {
    if (st !== 200 || !d || !d.ok) return;
    curCfg = d.cfg;
    curPresets = d.presets || {};
    syncDaySelects(d.days || []);

    var btnT = document.getElementById('btnToggle');
    btnT.className = 'btn ' + (curCfg.enabled ? 'green' : 'amber');
    btnT.innerHTML = curCfg.enabled ? '暂停全部监控' : '恢复全部监控';

    if (document.activeElement.id !== 'inLimit') document.getElementById('inLimit').value = curCfg.daily_limit;
    if (document.activeElement.id !== 'inRes') document.getElementById('inRes').value = curCfg.resolution;
    if (document.activeElement.id !== 'inSummaryHour') document.getElementById('inSummaryHour').value = curCfg.summary_hour || '20:30';
    document.getElementById('inSummaryAi').checked = !!curCfg.summary_use_ai;

    // 仅在没有聚焦房间编辑框时刷新房间卡片，避免打断输入
    var editingInput = document.activeElement && (document.activeElement.tagName === 'TEXTAREA' || (document.activeElement.tagName === 'INPUT' && document.activeElement.id.indexOf('r') === 0));
    if (!editingInput) {
      renderCamCards((d.runtime && d.runtime.available_streams) || [], (d.runtime && d.runtime.cams) || {});
    }

    var s = d.stats || {};
    document.getElementById('stCalls').innerHTML = (s.calls || 0) + ' / ' + curCfg.daily_limit;
    var byCam = s.by_cam || {};
    var parts = [];
    for (var k in byCam) { parts.push(getRoomLabel(k) + ': ' + byCam[k]); }
    document.getElementById('stByCam').innerHTML = parts.length ? esc(parts.join(' · ')) : '暂无';
    var cost = ((s.tokens || 0) / 1000000 * 0.10).toFixed(4);
    document.getElementById('stTok').innerHTML = (s.tokens || 0).toLocaleString() + ' ($' + cost + ')';
    document.getElementById('stMs').innerHTML = s.avg_ms ? (s.avg_ms + ' ms') : '--';
  });
}

function toggleEnable() {
  if (!curCfg) return;
  api('POST', '/api/config', { enabled: !curCfg.enabled }, function (st, d) {
    if (st === 200 && d && d.ok) {
      showMsg(d.cfg.enabled ? '已恢复全部监控' : '已暂停全部监控', false);
      loadStatus();
    }
  });
}

function saveGlobalCfg() {
  var body = {
    daily_limit: parseInt(document.getElementById('inLimit').value, 10) || 5000,
    resolution: document.getElementById('inRes').value,
    summary_hour: document.getElementById('inSummaryHour').value,
    summary_use_ai: document.getElementById('inSummaryAi').checked
  };
  api('POST', '/api/config', body, function (st, d) {
    if (st === 200 && d && d.ok) {
      showMsg('全局参数已保存', false);
      loadStatus();
    } else {
      showMsg('保存失败: ' + ((d && d.error) || st), true);
    }
  });
}

function toggleRoom(stream, checked) {
  api('POST', '/api/config', { room_update: { stream: stream, enabled: checked } }, function (st, d) {
    if (st === 200 && d && d.ok) {
      showMsg(getRoomLabel(stream) + (checked ? ' 已启用' : ' 已暂停'), false);
      loadStatus();
    }
  });
}

function togglePreview(stream) {
  openPreviews[stream] = !openPreviews[stream];
  var box = document.getElementById('prev_' + stream);
  var img = document.getElementById('prevImg_' + stream);
  var btn = document.getElementById('prevBtn_' + stream);
  if (btn) btn.innerHTML = openPreviews[stream] ? '收起画面' : '预览实时帧';
  if (box && img) {
    if (openPreviews[stream]) {
      box.style.display = 'block';
      refreshPreviewImg(stream);
    } else {
      box.style.display = 'none';
      img.removeAttribute('src');
    }
  }
}

function toggleRoomEditor(stream) {
  openEditors[stream] = !openEditors[stream];
  var el = document.getElementById('edit_' + stream);
  var btn = document.getElementById('editBtn_' + stream);
  if (el) el.style.display = openEditors[stream] ? 'block' : 'none';
  if (btn) btn.innerHTML = openEditors[stream] ? '收起规则' : '⚙️ 分房规则';
}

function applyRoomPreset(stream) {
  var sel = document.getElementById('rpre_' + stream);
  if (!sel) return;
  if (!confirm('确定将「' + getRoomLabel(stream) + '」的 AI 检测问题重置为所选模板？')) return;
  api('POST', '/api/config', { room_update: { stream: stream, apply_preset: sel.value } }, function (st, d) {
    if (st === 200 && d && d.ok) {
      showMsg(getRoomLabel(stream) + ' 已套用模板', false);
      renderedCamKeySig = '';
      loadStatus();
    } else {
      showMsg('套用失败: ' + ((d && d.error) || st), true);
    }
  });
}

function saveRoomCfg(stream) {
  var qTxt = document.getElementById('rq_' + stream).value;
  var qObj = null;
  try { qObj = JSON.parse(qTxt); } catch (e) {
    showMsg('JSON 格式有误: ' + e.message, true);
    return;
  }
  var ru = {
    stream: stream,
    label: document.getElementById('rlbl_' + stream).value,
    motion_pct: parseFloat(document.getElementById('rmot_' + stream).value) || 2.5,
    cooldown_sec: parseInt(document.getElementById('rcd_' + stream).value, 10) || 20,
    questions: qObj
  };
  api('POST', '/api/config', { room_update: ru }, function (st, d) {
    if (st === 200 && d && d.ok) {
      showMsg('已保存「' + ru.label + '」分房规则', false);
      openEditors[stream] = false;
      renderedCamKeySig = '';
      loadStatus();
    } else {
      showMsg('保存失败: ' + ((d && d.error) || st), true);
    }
  });
}

function analyzeNow(stream, btn) {
  btn.disabled = true;
  btn.innerHTML = '判断中...';
  showMsg('正在抓取「' + getRoomLabel(stream) + '」3秒短片并调用 Gemini Decision 1...', false);
  api('POST', '/api/analyze', { stream: stream }, function (st, d) {
    btn.disabled = false;
    btn.innerHTML = '立即抓拍';
    if (st === 200 && d && d.ok) {
      showMsg(getRoomLabel(stream) + ' 判断完成：耗时 ' + d.latency_ms + 'ms，消耗 ' + d.total_tokens + ' tokens', false);
      loadStatus();
      if (activeTab === 'timeline') loadTimelineAndSummary();
      if (activeTab === 'events') loadEvents();
    } else {
      showMsg('判断失败: ' + ((d && d.error) || st), true);
    }
  });
}

/* ── 时间线 & 每日总结 ── */
function onDayChange() {
  selectedDay = document.getElementById('selDay').value;
  loadTimelineAndSummary();
}

var lastSegments = [];
var barTipMap = [];

function fmtStateAct(stateLabel, mainAct) {
  if (!mainAct || mainAct === stateLabel) return stateLabel;
  if (mainAct.indexOf(stateLabel) !== -1) return mainAct;
  if (stateLabel.indexOf(mainAct) !== -1) return stateLabel;
  return stateLabel + ' · ' + mainAct;
}

function showBarTip(idx) {
  var el = document.getElementById('tlTip');
  if (!el || !barTipMap[idx]) return;
  el.innerHTML = barTipMap[idx];
  el.style.display = 'block';
}

function renderSegList() {
  var hideEmpty = document.getElementById('chkHideEmpty') && document.getElementById('chkHideEmpty').checked;
  var segs = [];
  for (var i = 0; i < lastSegments.length; i++) {
    if (hideEmpty && lastSegments[i].state === 'empty') continue;
    segs.push(lastSegments[i]);
  }
  var hiddenCnt = lastSegments.length - segs.length;
  document.getElementById('segCountHint').innerHTML = '显示 ' + segs.length + ' 段' + (hiddenCnt ? ('（已隐藏 ' + hiddenCnt + ' 段无人）') : '');
  if (!segs.length) {
    document.getElementById('segList').innerHTML = '<div class="empty">当前筛选条件下暂无活动时间段</div>';
    return;
  }
  var sHtml = '';
  for (var idx = 0; idx < segs.length; idx++) {
    var item = segs[idx];
    var snapId = item.sample_event_id;
    var snapBtn = snapId ? ('<button class="btn sm" onclick="toggleSnap(\'seg_' + idx + '\',' + snapId + ',this)">查看抓拍</button>') : '';
    var lbl = item.brief_alone ? '短暂离框/独自' : fmtStateAct(item.state_label, item.main_activity);
    var extra = '';
    if (item.ongoing) extra += ' <span class="tag sleep">💤 正在睡眠中</span>';
    if (item.stir_count > 0) extra += ' <span class="tag">翻身/安抚 ' + item.stir_count + ' 次</span>';
    if (item.max_safety >= 0.55) extra += ' <span class="tag alert">🚨 安全 ' + Math.round(item.max_safety * 100) + '%</span>';
    if (item.max_bed_edge >= 0.55) extra += ' <span class="tag alert">🛏️ 床沿 ' + Math.round(item.max_bed_edge * 100) + '%</span>';
    if (item.max_alone >= 0.55) extra += ' <span class="tag warn">' + (item.brief_alone ? '单帧离框 ' : '⚠️ 宝宝独自 ') + Math.round(item.max_alone * 100) + '%</span>';

    sHtml += '<div class="seg-item" style="border-left-color:' + item.color + '">'
      + '<div class="seg-top">'
      + '<div><span class="ev-time">' + esc(item.start_hm) + ' – ' + esc(item.end_hm) + '</span>'
      + ' <span style="color:#94a3b8;font-size:12px">(' + fmtDur(item.duration_min) + ' · ' + item.event_count + '次)</span>'
      + ' <span class="tag cam">' + esc(item.room_label) + '</span>'
      + ' <span class="tag ' + (item.state === 'sleeping' ? 'sleep' : 'choice') + '">' + esc(lbl) + '</span>'
      + extra + '</div>'
      + '<div>' + snapBtn + '</div>'
      + '</div>'
      + (snapId ? '<div class="snap-wrap" id="snap_seg_' + idx + '"><img alt="时段抓拍"></div>' : '')
      + '</div>';
  }
  document.getElementById('segList').innerHTML = sHtml;
}

function loadTimelineAndSummary() {
  var day = selectedDay || (curDays.length ? curDays[0] : '');
  var q = day ? ('?day=' + encodeURIComponent(day)) : '';

  api('GET', '/api/timeline' + q, null, function (st, d) {
    if (st !== 200 || !d || !d.ok) return;
    syncDaySelects(d.days || []);
    var kpi = d.stats || {};
    document.getElementById('kpiSleep').innerHTML = fmtDur(kpi.sleep_minutes);
    document.getElementById('kpiSleepSub').innerHTML = kpi.sleeping_now ? '💤 正在睡眠中（实时累计）' : '';
    document.getElementById('kpiAccomp').innerHTML = fmtDur(kpi.accompanied_minutes);
    document.getElementById('kpiAlone').innerHTML = (kpi.alone_count || 0) + ' 次 / ' + (kpi.max_alone_minutes || 0) + ' 分';
    document.getElementById('kpiAloneSub').innerHTML = kpi.brief_alone_count ? ('另有 ' + kpi.brief_alone_count + ' 次单帧短暂离框') : '';
    document.getElementById('kpiAlert').innerHTML = (kpi.alert_count || 0) + ' 次';

    // 图例
    var legHtml = '';
    var leg = d.legend || [];
    for (var i = 0; i < leg.length; i++) {
      legHtml += '<span class="tl-leg-item"><span class="tl-swatch" style="background:' + leg[i].color + '"></span>' + esc(leg[i].label) + '</span>';
    }
    document.getElementById('tlLegend').innerHTML = legHtml;

    // 24h 色带（支持点击查看详情，适配手机/iPad触屏）
    barTipMap = [];
    var tipBox = document.getElementById('tlTip');
    if (tipBox) tipBox.style.display = 'none';
    var bars = d.bars || [];
    if (!bars.length) {
      document.getElementById('tlBars').innerHTML = '<div class="empty">当日暂无时间轴数据</div>';
    } else {
      var bHtml = '';
      for (var bi = 0; bi < bars.length; bi++) {
        var b = bars[bi];
        var segsHtml = '';
        for (var si = 0; si < b.segments.length; si++) {
          var sg = b.segments[si];
          var leftPct = (sg.start_min / 1440.0 * 100.0).toFixed(2);
          var wPct = Math.max(0.55, ((sg.end_min - sg.start_min) / 1440.0 * 100.0)).toFixed(2);
          var desc = fmtStateAct(sg.state_label, sg.main_activity) + (sg.stir_count ? ('（翻身/安抚' + sg.stir_count + '次）') : '');
          var tipPlain = b.room_label + ' · ' + sg.start_hm + '–' + sg.end_hm + '（' + fmtDur(sg.duration_min) + '，' + sg.event_count + '次识别）· ' + desc;
          var tipIdx = barTipMap.length;
          barTipMap.push('<span class="tl-swatch" style="background:' + sg.color + ';vertical-align:middle;margin-right:6px"></span><strong>' + esc(b.room_label) + '</strong> ' + esc(sg.start_hm + ' – ' + sg.end_hm) + '（' + esc(fmtDur(sg.duration_min)) + ' · ' + sg.event_count + '次）· ' + esc(desc));
          segsHtml += '<div class="tl-seg" style="left:' + leftPct + '%;width:' + wPct + '%;background:' + sg.color + '" title="' + esc(tipPlain) + '" onclick="showBarTip(' + tipIdx + ')"></div>';
        }
        bHtml += '<div class="tl-room-row">'
          + '<div class="tl-room-title"><span>' + esc(b.room_label) + ' <span style="color:#64748b;font-weight:400">(' + esc(b.stream) + ')</span></span><span style="font-size:12px;color:#94a3b8">' + b.event_count + ' 次识别</span></div>'
          + '<div class="tl-track">' + segsHtml + '</div>'
          + '<div class="tl-axis"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div>'
          + '</div>';
      }
      document.getElementById('tlBars').innerHTML = bHtml;
    }

    lastSegments = d.segments || [];
    renderSegList();
  });

  api('GET', '/api/summary' + q, null, function (st, d) {
    if (st !== 200 || !d || !d.ok) return;
    renderSummary(d.summary, d.saved);
  });
}

function renderSummaryHtml(txt) {
  var safe = esc(txt || '暂无内容');
  safe = safe.replace(/\*\*([^*\n]+)\*\*/g, '<strong style="color:#f8fafc">$1</strong>');
  return safe;
}

function renderSummary(sum, saved) {
  if (!sum) return;
  document.getElementById('summaryBox').innerHTML = renderSummaryHtml(sum.summary_text);
  var modeTxt = sum.mode === 'preview' ? '实时规则预览（尚未固化，可点右上角生成 AI 日报）'
    : (sum.mode.indexOf('ai:') === 0 ? 'AI 日报 (' + sum.mode.slice(3) + ', ' + (sum.tokens_used || 0) + ' tokens)' : '规则统计日报');
  var timeTxt = sum.created_at ? ('生成于 ' + fmtTime(sum.created_at)) : '实时计算';
  document.getElementById('summaryMeta').innerHTML = '<span>模式：' + esc(modeTxt) + '</span><span>' + esc(timeTxt) + '</span>';
}

function generateSummaryNow() {
  var btn = document.getElementById('btnGenSummary');
  btn.disabled = true;
  btn.innerHTML = '生成中...';
  api('POST', '/api/summary/generate', { day: selectedDay || undefined }, function (st, d) {
    btn.disabled = false;
    btn.innerHTML = '✨ 立即生成/刷新今日日报';
    if (st === 200 && d && d.ok) {
      renderSummary(d.summary, true);
    } else {
      alert('生成日报失败: ' + ((d && d.error) || st));
    }
  });
}

/* ── 原始事件明细 ── */
function setFilter(f) {
  activeFilter = f;
  var btns = document.getElementById('filterBar').getElementsByTagName('button');
  for (var i = 0; i < btns.length; i++) {
    btns[i].className = 'fbtn' + (btns[i].getAttribute('data-f') === f ? ' active' : '');
  }
  renderEvents();
}

function renderEventTags(ev) {
  var ans = ev.answers || {};
  var sem = ev.semantic || {};
  var adultHere = (typeof sem.adult === 'number') ? (sem.adult >= 0.50) : false;
  var out = '<span class="tag cam">' + esc(ev.room_label || getRoomLabel(ev.stream)) + '</span>';
  for (var k in ans) {
    var v = ans[k];
    if (!v || typeof v !== 'object') continue;
    var noulVal = (typeof v.noul === 'number') ? v.noul
      : ((typeof v.probability === 'number') ? v.probability
      : ((typeof v.score === 'number') ? v.score : null));
    if (noulVal !== null) {
      var pct = Math.round(noulVal * 100);
      // 大人明确在场时，隐藏与 adult_present 矛盾的 toddler_alone 噪音标签
      if (k === 'toddler_alone' && adultHere) continue;
      var cls = '';
      if (k === 'safety_alert' && sem.is_safety_alert) cls = 'alert';
      else if (k === 'bed_edge_risk' && sem.is_bed_alert) cls = 'alert';
      else if (k === 'toddler_sleeping' && pct >= 55) cls = 'sleep';
      else if (k === 'toddler_alone' && sem.is_true_alone) cls = 'warn';
      else if ((k === 'door_or_fridge_open' || k === 'fridge_or_door_open') && pct >= 60) cls = 'warn';
      else if ((k === 'toddler_present' || k === 'adult_present') && pct >= 50) cls = 'yes';
      if (pct >= 25 || k === 'toddler_present' || k === 'adult_present' || k === 'toddler_sleeping' || cls === 'alert') {
        out += '<span class="tag ' + cls + '">' + esc(NOUL_LABELS[k] || k) + ' ' + pct + '%</span>';
      }
    } else if (typeof v.choice === 'string' && v.choice) {
      var bestK = v.choice;
      var bestV = (v.probabilities && typeof v.probabilities[bestK] === 'number')
        ? v.probabilities[bestK]
        : (typeof v.confidence === 'number' ? v.confidence : 1.0);
      // 如果后端已根据高置信度人像纠偏了 empty，展示纠偏后的活动文案
      var actTxt = (bestK === 'empty' && sem.state && sem.state !== 'empty') ? sem.activity_label : (ACT_MAP[bestK] || bestK);
      var cCls = bestK === 'toddler_sleeping' ? 'sleep' : ((bestK === 'toddler_near_edge' && !adultHere) ? 'alert' : 'choice');
      out += '<span class="tag ' + cCls + '">🎬 ' + esc(actTxt) + ' ' + Math.round(bestV * 100) + '%</span>';
    } else if (v.choice && typeof v.choice === 'object') {
      var bestK2 = '', bestV2 = -1;
      for (var ck in v.choice) {
        if (v.choice[ck] > bestV2) { bestV2 = v.choice[ck]; bestK2 = ck; }
      }
      if (bestK2) {
        var cCls2 = bestK2 === 'toddler_sleeping' ? 'sleep' : ((bestK2 === 'toddler_near_edge' && !adultHere) ? 'alert' : 'choice');
        out += '<span class="tag ' + cCls2 + '">🎬 ' + esc(ACT_MAP[bestK2] || bestK2) + ' ' + Math.round(bestV2 * 100) + '%</span>';
      }
    }
  }
  return out;
}

function renderEvents() {
  var list = document.getElementById('evList');
  var filtered = [];
  for (var i = 0; i < allEvents.length; i++) {
    var e = allEvents[i];
    var sem = e.semantic || {};
    if (activeFilter.indexOf('cam:') === 0 && e.stream !== activeFilter.slice(4)) continue;
    if (activeFilter === 'alone' && sem.state !== 'alone') continue;
    if (activeFilter === 'alert' && sem.state !== 'alert') continue;
    filtered.push(e);
  }
  if (!filtered.length) {
    list.innerHTML = '<div class="empty">当前筛选条件下暂无事件记录</div>';
    return;
  }
  var html = '';
  for (var j = 0; j < filtered.length; j++) {
    var ev = filtered[j];
    var sem2 = ev.semantic || {};
    var hl = sem2.state === 'alert' ? ' hl-alert' : (sem2.state === 'alone' ? ' hl-alone' : '');
    var trig = ev.trigger_type === 'manual' ? '手动抓拍'
      : (ev.trigger_type === 'idle_sleep_check' ? '静止入睡确认' : ('画面变动 ' + ev.diff_pct + '%'));
    var snapBtn = ev.has_snap ? ('<button class="btn sm" onclick="toggleSnap(\'ev_' + ev.id + '\',' + ev.id + ',this)">查看抓拍</button>') : '';
    html += '<div class="ev' + hl + '">'
      + '<div class="ev-head">'
      + '<div><span class="ev-time">' + fmtTime(ev.ts) + '</span> <span class="ev-meta">· ' + trig + ' · ' + ev.latency_ms + 'ms · ' + ev.total_tokens + ' tok</span></div>'
      + '<div>' + snapBtn + '</div>'
      + '</div>'
      + (ev.error ? '<div class="err-box">❌ ' + esc(ev.error) + '</div>' : '<div class="tags">' + renderEventTags(ev) + '</div>')
      + (ev.has_snap ? '<div class="snap-wrap" id="snap_ev_' + ev.id + '"><img alt="触发快照"></div>' : '')
      + '</div>';
  }
  list.innerHTML = html;
}

function loadEvents() {
  var day = document.getElementById('evDaySel').value;
  var url = '/api/events?limit=200' + (day ? '&day=' + encodeURIComponent(day) : '');
  api('GET', url, null, function (st, d) {
    if (st !== 200 || !d || !d.ok) return;
    allEvents = d.events || [];
    renderEvents();
  });
}

function toggleSnap(domKey, eventId, btn) {
  var box = document.getElementById('snap_' + domKey);
  if (!box) return;
  if (box.style.display === 'block') {
    box.style.display = 'none';
    btn.innerHTML = '查看抓拍';
  } else {
    var img = box.getElementsByTagName('img')[0];
    if (img && !img.getAttribute('src')) {
      img.src = '/api/snap/' + eventId;
    }
    box.style.display = 'block';
    btn.innerHTML = '收起抓拍';
  }
}

function clearEvents() {
  if (!confirm('确定清空全部历史事件日志、日报和触发快照吗？')) return;
  api('POST', '/api/events/clear', {}, function (st, d) {
    if (st === 200 && d && d.ok) {
      loadStatus();
      loadEvents();
      if (activeTab === 'timeline') loadTimelineAndSummary();
    }
  });
}

loadStatus();
setInterval(function () {
  if (activeTab === 'overview') loadStatus();
}, 6000);
setInterval(function () {
  if (activeTab !== 'overview') return;
  for (var s in openPreviews) {
    if (openPreviews[s]) refreshPreviewImg(s);
  }
}, 3000);
