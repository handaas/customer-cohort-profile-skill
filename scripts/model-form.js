const methods = {
  cluster: {kmeans: 'K-Means：数值特征', gower_kmedoids: 'Gower + K-Medoids：混合特征', hdbscan: 'HDBSCAN：密度分群，可不归群'},
  association: {fp_growth: 'FP-Growth：寻找可复现的特征组合'},
  classify: {logistic: '正则化逻辑回归', gradient_boosting: '梯度提升树分类'},
  regress: {ridge: '岭回归', random_forest: '随机森林回归'}
};
const gates = {
  cluster: '至少 100 家有可用特征的独立企业；不稳定的小群不能当成正式客群。',
  association: '至少 100 家可判断的企业；组合至少覆盖 10 家、且占 5%。共现不是因果。',
  classify: '每类至少有 30 家训练、10 家留出；没有独立历史标签，不能判断成交概率。',
  regress: '至少 200 家独立主体、40 家留出；只验证同一口径和单位的历史实际值。'
};
for (const id of ['targetColumn', 'targetDate', 'featureDate', 'numericFeatures', 'categoryFeatures']) {
  if (!$(id).multiple) opt($(id), '', '未指定 / 使用高级配置');
  for (const column of ctx.local_columns) opt($(id), column, column);
}
function showModelChoices() {
  const task = $('modelTask').value;
  const enabled = hasSnapshot && ['model', 'deep'].includes($('mode').value) && task in methods;
  $('guide').hidden = !enabled;
  if (!enabled) return;
  const select = $('method');
  if (select.dataset.task !== task) {
    select.replaceChildren();
    opt(select, '', '按数据类型自动选择 / 使用高级配置');
    for (const [value, name] of Object.entries(methods[task])) opt(select, value, name);
    select.dataset.task = task;
  }
  $('gate').textContent = gates[task];
  $('supervised').hidden = !['classify', 'regress'].includes(task) || ctx.local_columns.length === 0;
}
function applyModelChoices(settings) {
  if (!(settings.task in methods)) return;
  if ($('method').value) {
    delete settings.methods;
    settings.method = $('method').value;
  }
  if ($('supervised').hidden || !$('targetColumn').value) return;
  const definition = $('targetMeaning').value.trim();
  const unit = $('targetUnit').value.trim() || (settings.task === 'classify' ? '类别' : '');
  const column = $('targetColumn').value, time = $('targetDate').value;
  if (!definition || !time || column === time || (settings.task === 'regress' && !unit)) {
    throw Error('请补全独立的结果日期、结果定义和数值单位；不能用结果列当日期。');
  }
  const asOf = $('featureDate').value;
  const numeric = vals($('numericFeatures')), categories = vals($('categoryFeatures'));
  const inputs = [...numeric, ...categories];
  if (!asOf || asOf === time || asOf === column || inputs.length === 0) {
    throw Error('请选择独立的特征可知日期和至少一个输入特征。');
  }
  if (new Set(inputs).size !== inputs.length || inputs.some(c => [column, time, asOf].includes(c))) {
    throw Error('输入特征不能重复，也不能使用目标列或日期列。');
  }
  settings.features = {...settings.features, as_of_column: asOf, local_columns: inputs.map(name => ({
    name, column: name, type: numeric.includes(name) ? 'numeric' : 'categorical'
  }))};
  if (!$('authorizeLocalTarget').checked) throw Error('请确认本次本地历史目标使用授权。');
  settings.authorization = {...settings.authorization, local_data: true, target: true};
  settings.target = {source: 'local_column', kind: settings.task === 'regress' ? 'numeric' : 'categorical', authorized: true, column, definition, unit, time: {kind: 'column', column: time}};
}
$('mode').addEventListener('change', showModelChoices);
$('modelTask').addEventListener('change', showModelChoices);
showModelChoices();
