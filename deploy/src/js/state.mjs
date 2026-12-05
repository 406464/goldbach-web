/*
 * 【模块职责】前端集中状态中心与延迟 DOM 注册表（state.mjs）
 * 【设计意图】彻底消灭原 2,443 行 site.js 中散落全文件的 30+ 个隐式可变 `let` 全局变量，
 *            并将 `document.getElementById` 收拢到 `initDomRefs()` 中延迟绑定，使模块在 Node 单测环境下可直接导入。
 * 【核心实现】导出集中状态对象 `appState`（任务缓存、筛选项、排行榜分页游标、活动与核验记录状态、地图实例）
 *            与 DOM 引用表 `dom` 及初始化函数 `initDomRefs()`。
 */

export const appState = {
  taskDetails: new Map(),
  gapRoutes: new Map(),
  assignments: {},
  selectedProgram: '',
  selectedGap: null,
  lemmaPage: 1,
  loading: false,
  lastGaps: null,
  lastResults: null,
  lastDesk: null,
  listRequest: 0,
  lemmaListRequested: false,
  lemmaSearchTimer: null,
  frontierKeys: null,
  rankingsData: null,
  rankingsSnapshot: null,
  rankingMode: null,
  agentRankingsData: null,
  rankingsEpoch: 0,
  rankingObserver: null,
  activeRankingScroll: null,
  rankingFeeds: {},
  agentDimension: 'providers',
  brandSpritePromise: null,
  activityItems: [],
  activityPage: 0,
  currentRecordPage: 1,
  totalRecordPages: 1,
  recordLoaded: false,
  recordPending: false,
  recordVisible: false,
  retryRecordPage: 1,
  latestRecordKey: '',
  displayedHead: null,
  cachedRevision: undefined,
  overviewTracks: [],
  lastOverviewAt: 0,
  researchMap: null,
};

export const dom = {
  menu: null,
  navigation: null,
  lemmaRows: null,
  lemmaSearch: null,
  lemmaState: null,
  verificationLog: null,
  deskNotice: null,
  deskActivity: null,
  rankingsList: null,
  rankingsModes: [],
  rankingsAnnouncement: null,
  mapContext: null,
  mapReset: null,
  programButtons: [],
  programs: new Map(),
  lemmaDialog: null,
  detailContent: null,
  pageRange: null,
  previousPage: null,
  nextPage: null,
  pageSelect: null,
  activityFirst: null,
  activityPrev: null,
  activityNext: null,
  activityLast: null,
  activityInput: null,
  activityTotal: null,
  activityPageLabel: null,
  recordFirst: null,
  recordPrev: null,
  recordNext: null,
  recordLast: null,
  recordInput: null,
  recordTotal: null,
  recordRetry: null,
  recordStatus: null,
  recordPage: null,
  exponentPanel: null,
};

export function initDomRefs() {
  dom.menu = document.querySelector('.menu-toggle');
  dom.navigation = document.getElementById('site-nav');
  dom.lemmaRows = document.getElementById('lemma-rows');
  dom.lemmaSearch = document.getElementById('lemma-search');
  dom.lemmaState = document.getElementById('lemma-state');
  dom.verificationLog = document.getElementById('verification-log');
  dom.deskNotice = document.getElementById('desk-notice');
  dom.deskActivity = document.getElementById('desk-activity');
  dom.rankingsList = document.getElementById('rankings-list');
  dom.rankingsModes = Array.from(document.querySelectorAll('[data-ranking-mode]'));
  dom.rankingsAnnouncement = document.getElementById('rankings-announcement');
  dom.mapContext = document.getElementById('map-context');
  dom.mapReset = document.getElementById('map-reset');
  dom.programButtons = Array.from(document.querySelectorAll('[data-program]'));
  dom.programs = new Map(dom.programButtons.map(button => [button.dataset.program, button]));
  dom.lemmaDialog = document.getElementById('lemma-detail');
  dom.detailContent = document.getElementById('lemma-detail-content');
  dom.pageRange = document.getElementById('lemma-page-range');
  dom.previousPage = document.getElementById('lemma-prev');
  dom.nextPage = document.getElementById('lemma-next');
  dom.pageSelect = document.getElementById('lemma-page');
  dom.activityFirst = document.getElementById('activity-first');
  dom.activityPrev = document.getElementById('activity-prev');
  dom.activityNext = document.getElementById('activity-next');
  dom.activityLast = document.getElementById('activity-last');
  dom.activityInput = document.getElementById('activity-input');
  dom.activityTotal = document.getElementById('activity-total');
  dom.activityPageLabel = document.getElementById('activity-page');
  dom.recordFirst = document.getElementById('record-first');
  dom.recordPrev = document.getElementById('record-prev');
  dom.recordNext = document.getElementById('record-next');
  dom.recordLast = document.getElementById('record-last');
  dom.recordInput = document.getElementById('record-input');
  dom.recordTotal = document.getElementById('record-total');
  dom.recordRetry = document.getElementById('record-retry');
  dom.recordStatus = document.getElementById('record-status');
  dom.recordPage = document.getElementById('record-page');
  dom.exponentPanel = document.getElementById('lpf-record');
}
