#!/usr/bin/env python3
"""Static-first chart embedding for the HandaaS report renderer.

Renders every empty ``.chart-canvas`` placeholder in a finished HTML report into
a real, viewable SVG at report-generation time, using the skill-local ECharts
bundle and the system ``node`` binary in *one* subprocess per report. The
browser later upgrades the same placeholder to the interactive ECharts layer;
until (and unless) that upgrade succeeds, the static SVG stays visible, so the
report shows charts even with JavaScript disabled.

Contract
--------
* ``CHART_OPTIONS_JS`` defines ``handaasChartOption(spec)`` — the single option
  factory shared by the static (Node/SSR) renderer and the browser bootstrap.
  Initial animations are disabled (including the gauge ``valueAnimation``) so
  the first synchronous ``setOption`` already produces the final geometry.
* ``embed_static_charts(document, vendor_path)`` mutates nothing; it returns the
  document with, for each empty ``.chart-canvas``:
  - a ``<div class="chart-frame" data-chart-state="static">`` wrapper holding a
    ``<div class="chart-static">`` with the deterministic SSR SVG (ids prefixed
    ``static-chart-<ordinal>-``), the original ``.chart-canvas`` (hidden-but-
    sized overlay for the interactive layer) and a ``<p class="chart-status">``
    for interaction status;
  - shared frame CSS and the ``CHART_OPTIONS_JS`` script injected just before
    the document's first ``<script>`` tag (which precedes the embedded vendor),
    so options are always defined before vendor/bootstrap execution.
  Documents without any chart placeholder are returned unchanged; no Node
  subprocess is started and no Node installation is required in that case.
* Any failure (missing vendor/Node, unparseable or inconsistent specs, renderer
  errors) raises ``RuntimeError`` — reports are never emitted with silently
  blank charts. Subprocess stderr is sanitized before it reaches the error
  message.

Only the Python standard library is used; no new npm/Python dependencies.
"""

from __future__ import annotations

import html
import json
import pathlib
import re
import shutil
import subprocess
from typing import Any, Dict, List, Sequence

__all__ = ["CHART_OPTIONS_JS", "embed_static_charts"]


# --------------------------------------------------------------------------- #
# Shared option factory (browser + SSR). Keep styles/values identical to the
# original renderer bootstrap; add animation:false for real initial geometry.
# --------------------------------------------------------------------------- #

CHART_OPTIONS_JS = r"""function handaasChartOption(spec, containerWidth){
  var TYPES=['line','bar','pie','gauge','radar','dot','scatter','heatmap','composition'];
  if(!spec || TYPES.indexOf(spec.type)<0){return null;}
  var PALETTE=['#154b82','#2b74b9','#0e8a87','#c98223','#5c7fa3','#8ba4be','#3b648f','#d9a441','#4c9f9e','#6f879e'];
  var report=spec.layout==='portfolio';
  var cw=(typeof containerWidth==='number' && isFinite(containerWidth) && containerWidth>60)?containerWidth:((spec.frame && spec.frame[0])||828);
  var narrow=cw<480;
  var FONTS="-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif";
  var UNIT=spec.value_unit?String(spec.value_unit):'';
  function txt(value){return value===null||value===undefined?'':String(value);}
  function isNum(value){return typeof value==='number' && isFinite(value);}
  function labelWidth(names,min,max){
    var longest=0;
    if(names){for(var i=0;i<names.length;i++){longest=Math.max(longest,txt(names[i]).length);}}
    return Math.min(max,Math.max(min,longest*11+18));
  }
  var opt={animation:false,color:PALETTE,tooltip:{trigger: spec.type==='pie'?'item':'axis'},textStyle:{fontFamily:FONTS,fontSize:narrow?11:12,color:'#243447'},grid:{left:48,right:24,top:30,bottom:40},legend:{top:0,textStyle:{fontSize:11,color:'#475569'}}};
  if(spec.type==='line'){
    var lineX=spec.x||[];
    opt.xAxis={type:'category',data:lineX,axisLabel:{fontSize:11,interval: typeof spec.label_interval==='number'?spec.label_interval:0,rotate: typeof spec.rotate==='number'?spec.rotate:(lineX.length>6?35:0)}};
    if(spec.x_label){opt.xAxis.name=String(spec.x_label);opt.xAxis.nameLocation='middle';opt.xAxis.nameGap=26;opt.xAxis.nameTextStyle={fontSize:10};}
    opt.yAxis={type:'value',axisLabel:{fontSize:10}};
    if(spec.zero_start===true){opt.yAxis.min=0;}
    if(spec.y_label){opt.yAxis.name=String(spec.y_label);opt.yAxis.nameLocation='middle';opt.yAxis.nameGap=42;opt.yAxis.nameTextStyle={fontSize:10};}
    opt.grid={left:spec.y_label?66:52,right:26,top:spec.show_labels===false?24:32,bottom:spec.x_label?52:(lineX.length>6?50:42)};
    opt.series=(spec.series||[]).map(function(s){
      var lab={show:spec.show_labels!==false,position:'top',fontSize:10};
      if(UNIT){lab.formatter=function(p){return p.value===null||p.value===undefined?'':String(p.value)+UNIT;};}
      return {name:s.name,type:'line',smooth:spec.smooth===false?false:true,areaStyle: spec.area?{opacity:0.18}:undefined,stack: spec.stack?s.name:undefined,data:s.data,connectNulls:spec.connect_nulls===true,label:lab,symbol:'circle',symbolSize:spec.symbol_size||5};
    });
    if(spec.safe_tooltip===true){
      opt.tooltip={trigger:'axis',renderMode:'richText',formatter:function(params){
        if(!params){return '';}
        var list=params.length?params:[params];
        var lines=[];
        if(list.length){lines.push(txt(list[0].axisValue));}
        for(var i=0;i<list.length;i++){
          var item=list[i];
          if(item.value===null||item.value===undefined){continue;}
          lines.push(txt(item.seriesName)+'：'+txt(item.value)+(UNIT?UNIT:''));
        }
        return lines.join('\n');
      }};
    }else if(spec.stack){opt.tooltip={trigger:'axis'};}
  }else if(spec.type==='bar'){
    var horiz=spec.orient==='h';
    var cats=spec.names||[], vals=spec.values||[], barColors=spec.bar_colors||null;
    var left=narrow?labelWidth(cats,84,Math.max(96,Math.floor(cw*0.44))):(report?labelWidth(cats,100,230):labelWidth(cats,84,240));
    var axisName=spec.value_label?String(spec.value_label):'';
    var axisLineStyle={show:true,lineStyle:{color:'#cbd5e1'}};
    var splitLineStyle={show:true,lineStyle:{color:'#e8eef5',type:'dashed'}};
    if(horiz){
      opt.yAxis={type:'category',data:cats,inverse:spec.inverse===true,axisTick:{show:false},axisLine:axisLineStyle,axisLabel:{fontSize:narrow?10:11,color:'#243447',width:Math.max(60,left-(narrow?10:14)),overflow:'break',lineHeight:narrow?12:13}};
      opt.xAxis={type:'value',axisTick:{show:false},axisLine:{show:false},splitLine:splitLineStyle,axisLabel:{fontSize:10,color:'#64748b',hideOverlap:true}};
      if(narrow){opt.xAxis.minInterval=1;opt.xAxis.splitNumber=2;}
      else if(report){opt.xAxis.minInterval=1;opt.xAxis.splitNumber=4;}
      if(spec.zero_start===true){opt.xAxis.min=0;}
      if(axisName){opt.xAxis.name=axisName;opt.xAxis.nameLocation='middle';opt.xAxis.nameGap=24;opt.xAxis.nameTextStyle={fontSize:10,color:'#64748b'};}
      opt.grid={left:left,right:narrow?40:(report?44:(UNIT?56:36)),top:report?10:20,bottom:axisName?44:30};
    }else{
      opt.xAxis={type:'category',data:cats,axisTick:{show:false},axisLine:axisLineStyle,axisLabel:{fontSize:narrow?10:11,color:'#243447',interval:narrow?'auto':0,rotate:cats.length>6?35:0,width:narrow?72:96,overflow:'truncate',hideOverlap:true}};
      opt.yAxis={type:'value',axisTick:{show:false},axisLine:{show:false},splitLine:splitLineStyle,axisLabel:{fontSize:10,color:'#64748b'}};
      if(spec.zero_start===true){opt.yAxis.min=0;}
      if(axisName){opt.yAxis.name=axisName;opt.yAxis.nameLocation='middle';opt.yAxis.nameGap=42;opt.yAxis.nameTextStyle={fontSize:10,color:'#64748b'};}
      opt.grid={left:narrow?44:(axisName?64:52),right:narrow?14:24,top:30,bottom:axisName?54:44};
    }
    var barLabel={show:true,position:horiz?'right':'top',fontSize:narrow?10:11,color:'#152232',fontWeight:600};
    if(UNIT){barLabel.formatter=function(p){return p.value===null||p.value===undefined?'':String(p.value)+UNIT;};}
    var barData=barColors?vals.map(function(v,idx){return {value:v,itemStyle:{color:barColors[idx]||PALETTE[0]}}; }):vals;
    opt.series=[{type:'bar',data:barData,itemStyle:{color:PALETTE[0],borderRadius:horiz?[0,4,4,0]:[4,4,0,0]},label:barLabel,barMaxWidth:narrow?22:34}];
    if(spec.safe_tooltip===true){
      opt.tooltip={trigger:'axis',axisPointer:{type:'shadow'},renderMode:'richText',formatter:function(params){
        if(!params||!params.length){return '';}
        var p=params[0], value=p.value;
        if(value&&typeof value==='object'){value=value.value;}
        return txt(p.name)+'：'+txt(value)+(UNIT?UNIT:'');
      }};
    }else{
      opt.tooltip={trigger:'axis',axisPointer:{type:'shadow'}};
    }
  }else if(spec.type==='composition'){
    var groups=spec.groups, tiers=spec.categories;
    var scaleColors={'大型企业':'#0f3b69','中型企业':'#2673b8','小型企业':'#6ba5cc','微型企业':'#cfe0ee'};
    var compLeft=narrow?Math.min(104,Math.floor(cw*0.34)):121;
    opt.color=tiers.map(function(tier){return scaleColors[tier];});
    opt.grid={left:compLeft,right:narrow?12:18,top:8,bottom:narrow?72:66};
    opt.legend={bottom:3,left:'center',selectedMode:false,itemWidth:10,itemHeight:10,itemGap:narrow?8:12,textStyle:{fontSize:narrow?10:11,color:'#334155'}};
    opt.xAxis={type:'value',min:0,max:100,interval:narrow?50:25,axisTick:{show:false},axisLine:{show:false},splitLine:{lineStyle:{color:'#e8eef5',type:'dashed'}},axisLabel:{formatter:'{value}%',fontSize:10,color:'#64748b'}};
    opt.yAxis={type:'category',data:groups.map(function(g){return g.name+'\n'+g.known+' 家有规模记录';}),inverse:true,
      axisTick:{show:false},axisLine:{lineStyle:{color:'#cbd5e1'}},axisLabel:{fontSize:narrow?10:11,color:'#243447',width:narrow?Math.max(64,compLeft-12):105,overflow:'break',lineHeight:narrow?13:15}};
    opt.series=tiers.map(function(tier,i){
      var dark=tier==='大型企业'||tier==='中型企业';
      return {name:tier,type:'bar',stack:'scale',barMaxWidth:27,
        data:groups.map(function(g){return {value:100*g.counts[i]/g.known,h:g.counts[i],k:g.known,group:g.name};}),
        label:{show:true,position:'inside',color:dark?'#fff':'#102a43',fontSize:11,fontWeight:600,
          formatter:function(p){return p.value>=16?Math.round(p.value)+'%':'';}}};
    });
    opt.tooltip={trigger:'item',renderMode:'richText',formatter:function(p){
      var d=p.data;return d.group+'\n'+p.seriesName+'：'+d.h+' / '+d.k+' 家（'+(Math.round(d.value*10)/10)+'%）';
    }};
  }else if(spec.type==='pie'){
    opt.series=[{type:'pie',
      radius:narrow?(spec.donut?['34%','54%']:'52%'):(spec.donut?['46%','70%']:'68%'),
      center:narrow?['50%','38%']:['50%','50%'],
      data:spec.data,itemStyle:{borderColor:'#fff',borderWidth:2,borderRadius:4},
      label:narrow?{fontSize:10,color:'#243447',formatter:'{d}%'}:{fontSize:11,color:'#243447',formatter:'{b}: {c} ({d}%)'},
      labelLine:{length:narrow?6:10,length2:narrow?6:10,lineStyle:{color:'#94a3b8'}},
      labelLayout:{hideOverlap:true},avoidLabelOverlap:true}];
    opt.legend=narrow?{show:true,bottom:2,left:'center',itemWidth:10,itemHeight:10,itemGap:8,textStyle:{fontSize:10,color:'#334155'}}:{show:false};
    if(spec.safe_tooltip===true){
      opt.tooltip={trigger:'item',renderMode:'richText',formatter:function(p){
        return txt(p.name)+'：'+txt(p.value)+(UNIT?UNIT:'')+'（'+(p.percent===null||p.percent===undefined?'':p.percent)+'%）';
      }};
    }else{
      opt.tooltip={trigger:'item',formatter:'{b}: {c} ({d}%)'};
    }
  }else if(spec.type==='gauge'){
    var v=spec.value, mx=spec.max||100;
    var col=v/mx>0.66?'#dc2626':(v/mx>0.33?'#d97706':'#059669');
    opt.series=[{type:'gauge',min:0,max:mx,progress:{show:true,width:14,itemStyle:{color:col}},axisLine:{lineStyle:{width:14}},axisTick:{show:false},splitLine:{length:8,lineStyle:{color:'#fff'}},pointer:{width:5},detail:{valueAnimation:false,formatter:'{value}',fontSize:28,color:col,offsetCenter:[0,'30%']},data:[{value:v,name:spec.level||''}],title:{fontSize:13,color:'#475569',offsetCenter:[0,'62%']}}];
  }else if(spec.type==='radar'){
    var RADAR_COLS=['#0b3768','#d97706','#059669','#dc2626','#7c3aed'];
    opt.color=RADAR_COLS;
    opt.radar={indicator:spec.indicators,radius:'62%',axisName:{color:'#334155',fontSize:11,fontWeight:600},splitArea:{areaStyle:{color:['#f8fbff','#eef4fb']}}};
    opt.series=[{type:'radar',lineStyle:{width:2.2},areaStyle:{opacity:0.16},data:(spec.series||[]).map(function(s,i){var c=s.color||RADAR_COLS[i%RADAR_COLS.length];return Object.assign({},s,{itemStyle:{color:c},lineStyle:{color:c,width:2.2},areaStyle:{color:c,opacity:0.16}});})}];
  }else if(spec.type==='dot'){
    var dotNames=spec.names||[], dotValues=spec.values||[], dotCounts=spec.counts||[];
    var dotLeft=narrow?labelWidth(dotNames,80,Math.max(88,Math.floor(cw*0.40))):labelWidth(dotNames,90,240);
    var dotData=[];
    for(var di=0;di<dotNames.length;di++){
      var dc=dotCounts[di]||{};
      dotData.push({name:dotNames[di],value:[isNum(dotValues[di])?dotValues[di]:0,di],h:dc.h,k:dc.k});
    }
    opt.legend={show:false};
    opt.grid={left:dotLeft,right:narrow?76:92,top:18,bottom:spec.x_label?56:44};
    opt.xAxis={type:'value',min:0,max:100,name:spec.x_label?String(spec.x_label):'占可判断企业比例（%）',nameLocation:'middle',nameGap:28,nameTextStyle:{fontSize:10},axisLabel:{fontSize:10,formatter:'{value}%'}};
    opt.yAxis={type:'category',data:dotNames,inverse:spec.inverse!==false,axisLabel:{fontSize:narrow?10:11,width:Math.max(56,dotLeft-(narrow?10:14)),overflow:'break',lineHeight:12}};
    opt.series=[{type:'scatter',data:dotData,symbolSize:13,itemStyle:{color:PALETTE[0]},label:{show:true,position:'right',distance:6,fontSize:10,formatter:function(p){
      var d=p.data||{};
      var pct=Math.round((p.value&&p.value.length?p.value[0]:0)*10)/10;
      return (typeof d.h==='number'&&typeof d.k==='number'?d.h+'/'+d.k+' · ':'')+pct+'%';
    }},labelLayout:{hideOverlap:false},emphasis:{focus:'series'}}];
    opt.tooltip={trigger:'item',renderMode:'richText',formatter:function(p){
      var d=p.data||{};
      var pct=Math.round((p.value&&p.value.length?p.value[0]:0)*10)/10;
      return txt(p.name)+'\n命中 '+txt(d.h)+' / 可判断 '+txt(d.k)+' 家\n占比 '+pct+'%';
    }};
  }else if(spec.type==='scatter'){
    var pts=spec.points||[];
    var scatterData=[];
    for(var pi=0;pi<pts.length;pi++){
      var pt=pts[pi];
      scatterData.push({name:pt.name||pt.label,value:[pt.x,pt.y],h:pt.value,k:pt.denom,xCount:pt.x_count,yCount:pt.y_count});
    }
    var xLabel=spec.x_label?String(spec.x_label):'';
    var yLabel=spec.y_label?String(spec.y_label):'';
    opt.legend={show:false};
    opt.grid={left:66,right:30,top:22,bottom:58};
    opt.xAxis={type:'value',scale:true,name:xLabel,nameLocation:'middle',nameGap:30,nameTextStyle:{fontSize:10},axisLabel:{fontSize:10}};
    if(spec.x_domain && spec.x_domain.length===2 && isNum(spec.x_domain[0]) && isNum(spec.x_domain[1]) && spec.x_domain[0]<spec.x_domain[1]){opt.xAxis.min=spec.x_domain[0];opt.xAxis.max=spec.x_domain[1];}
    opt.yAxis={type:'value',name:yLabel,nameLocation:'middle',nameGap:44,nameTextStyle:{fontSize:10},axisLabel:{fontSize:10}};
    if(spec.y_domain && spec.y_domain.length===2 && isNum(spec.y_domain[0]) && isNum(spec.y_domain[1])){opt.yAxis.min=spec.y_domain[0];opt.yAxis.max=spec.y_domain[1];}
    if(spec.y_percent===true && spec.y_scale==='fraction'){
      opt.yAxis.axisLabel.formatter=function(value){return Math.round(value*1000)/10+'%';};
    }else if(spec.y_percent===true){
      opt.yAxis.axisLabel.formatter='{value}%';
    }
    opt.series=[{type:'scatter',data:scatterData,symbolSize:spec.symbol_size||12,itemStyle:{color:PALETTE[0],opacity:0.9},label:{show:spec.show_labels!==false,position:'top',fontSize:9.5,formatter:function(p){return txt(p.data&&p.data.name);}},labelLayout:{hideOverlap:true},emphasis:{focus:'series',label:{show:true}}}];
    opt.tooltip={trigger:'item',renderMode:'richText',formatter:function(p){
      var d=p.data||{}, values=p.value||[];
      var yText=txt(values[1]);
      if(spec.y_percent===true){
        yText=spec.y_scale==='fraction'?(Math.round(values[1]*1000)/10+'%'):(yText+'%');
      }
      var detail=isNum(d.xCount)&&isNum(d.yCount)
        ? '\n'+txt(spec.x_count_label)+'：'+d.xCount+' 家\n'+txt(spec.y_count_label)+'：'+d.yCount+' 家'
        : isNum(d.h)&&isNum(d.k) ? '\nH/K：'+d.h+'/'+d.k+' 家' : '';
      return txt(d.name)+'\n'+xLabel+'：'+txt(values[0])+'\n'+yLabel+'：'+yText+detail;
    }};
  }else if(spec.type==='heatmap'){
    var hRows=spec.rows||[], hCols=spec.columns||[], hCells=spec.cells||[];
    var rowIndex=Object.create(null), colIndex=Object.create(null);
    for(var ri=0;ri<hRows.length;ri++){rowIndex[hRows[ri]]=ri;}
    for(var ci=0;ci<hCols.length;ci++){colIndex[hCols[ci]]=ci;}
    var heatData=[], valueLow=null, valueHigh=null;
    for(var hi=0;hi<hCells.length;hi++){
      var cell=hCells[hi];
      if(!cell || rowIndex[cell.row]===undefined || colIndex[cell.column]===undefined || !isNum(cell.value)){continue;}
      heatData.push({value:[colIndex[cell.column],rowIndex[cell.row],cell.value]});
      if(valueLow===null||cell.value<valueLow){valueLow=cell.value;}
      if(valueHigh===null||cell.value>valueHigh){valueHigh=cell.value;}
    }
    if(!heatData.length){return null;}
    if(spec.value_domain && spec.value_domain.length===2 && isNum(spec.value_domain[0]) && isNum(spec.value_domain[1]) && spec.value_domain[0]<=spec.value_domain[1]){valueLow=spec.value_domain[0];valueHigh=spec.value_domain[1];}
    if(valueHigh<=valueLow){valueHigh=valueLow+1;}
    var darkThreshold=valueLow+0.55*(valueHigh-valueLow);
    for(var hdi=0;hdi<heatData.length;hdi++){
      var hv=heatData[hdi].value[2];
      heatData[hdi].label={color:hv>=darkThreshold?'#ffffff':'#152232',fontWeight:600};
    }
    var heatLeft=narrow?labelWidth(hRows,76,Math.min(130,Math.floor(cw*0.40))):labelWidth(hRows,100,280)+18;
    var heatLongest=0;
    for(var hc=0;hc<hCols.length;hc++){heatLongest=Math.max(heatLongest,txt(hCols[hc]).length);}
    var heatRotate=(hCols.length>6||heatLongest>4)?30:0;
    var heatFont=narrow?10:(report?12:10);
    opt.legend={show:false};
    opt.grid={left:heatLeft,right:20,top:16,bottom:report?52:74};
    opt.xAxis={type:'category',data:hCols,axisTick:{show:false},axisLine:{lineStyle:{color:'#cbd5e1'}},axisLabel:{fontSize:heatFont,color:'#243447',interval:0,rotate:report?0:heatRotate,
      width:report?82:112,overflow:'break',lineHeight:14},splitArea:{show:false}};
    opt.yAxis={type:'category',data:hRows,inverse:true,axisTick:{show:false},axisLine:{lineStyle:{color:'#cbd5e1'}},axisLabel:{fontSize:heatFont,color:'#243447',width:Math.max(50,heatLeft-14),
      overflow:report?'break':'truncate',lineHeight:14},splitArea:{show:false}};
    opt.visualMap={show:!report,min:valueLow,max:valueHigh,calculable:false,orient:'horizontal',left:'center',bottom:2,
      itemWidth:10,itemHeight:112,textStyle:{fontSize:10,color:'#475569'},
      text:[txt(valueHigh)+(UNIT?' '+UNIT:''),txt(valueLow)+(UNIT?' '+UNIT:'')],
      inRange:{color:spec.colors||['#f1f6fb','#9ec5e8','#154b82']}};
    opt.series=[{name:spec.value_label?String(spec.value_label):'计数',type:'heatmap',data:heatData,
      label:{show:true,fontSize:heatFont,formatter:function(p){return txt(p.value[2]);}},
      itemStyle:{borderColor:'#fff',borderWidth:2,borderRadius:3},emphasis:{itemStyle:{shadowBlur:6,shadowColor:'rgba(15,23,42,.25)'}}}];
    opt.tooltip={trigger:'item',renderMode:'richText',formatter:function(p){
      var values=p.value||[];
      var rowName=txt(hRows[values[1]]), colName=txt(hCols[values[0]]);
      return rowName+' / '+colName+'\n'+txt(spec.value_label||'计数')+'：'+txt(values[2])+(UNIT?UNIT:'');
    }};
  }
  return opt;
}
"""


# --------------------------------------------------------------------------- #
# Shared frame CSS. Injected before the first <script> tag so it always lands
# after (and therefore wins over) renderer template CSS at equal specificity.
# The static layer is visible by default; the interactive canvas overlay is
# hidden but sized, and is revealed only when frame[data-chart-state="ready"].
# Print always uses the static layer.
# --------------------------------------------------------------------------- #

_FRAME_CSS = """<style>
.chart-frame{position:relative;width:100%;height:var(--chart-height,300px);}
.chart-box-gauge .chart-frame{height:240px;}
.chart-static{position:absolute;top:0;left:0;width:100%;height:100%;overflow:hidden;}
.chart-static svg{display:block;width:100%;height:100%;}
.chart-frame .chart-static-compact{display:none;}
@media screen and (max-width:620px){
  .chart-frame[data-compact] .chart-static-wide{display:none;}
  .chart-frame[data-compact] .chart-static-compact{display:block;}
}
.chart-frame .chart-canvas{position:absolute;top:0;left:0;width:100%;height:100% !important;visibility:hidden;z-index:1;}
.chart-frame[data-chart-state="ready"] .chart-canvas{visibility:visible;}
.chart-frame[data-chart-state="ready"] .chart-static{visibility:hidden;}
.chart-frame .chart-status{position:absolute;left:0;right:0;bottom:0;margin:0;padding:2px 8px;font-size:11px;color:#64748b;text-align:center;background:rgba(255,255,255,.88);z-index:2;}
.chart-frame .chart-status:empty{display:none;}
@media print{
  .chart-frame{height:auto;overflow:visible;}
  .chart-frame .chart-canvas{display:none !important;visibility:hidden;}
  .chart-frame .chart-static{position:static;display:block !important;visibility:visible !important;}
  .chart-frame .chart-static-compact{display:none !important;}
  .chart-frame .chart-status{display:none;}
  .chart-static svg{height:auto;}
}
</style>"""


# --------------------------------------------------------------------------- #
# Node SSR runner: one subprocess per report, jobs as JSON on stdin, SVGs as
# JSON on stdout. Only JSON data crosses the process boundary — never report
# markup — and the same handaasChartOption factory drives both layers.
# --------------------------------------------------------------------------- #

_NODE_SSR_JS = (
    r"""
var vendorPath=process.argv[1];
var echarts;
try{echarts=require(vendorPath);}catch(e){process.stderr.write('load');process.exit(3);}
if(!echarts||typeof echarts.init!=='function'){process.stderr.write('load');process.exit(3);}
"""
    + CHART_OPTIONS_JS
    + r"""
var input='';
process.stdin.setEncoding('utf8');
process.stdin.on('data',function(chunk){input+=chunk;});
process.stdin.on('end',function(){
  var jobs=null;
  try{jobs=JSON.parse(input);}catch(e){process.stderr.write('parse');process.exit(3);}
  if(!Array.isArray(jobs)){process.stderr.write('parse');process.exit(3);}
  var out=[];
  try{
    for(var i=0;i<jobs.length;i++){
      var job=jobs[i];
      var chart=echarts.init(null,null,{renderer:'svg',ssr:true,width:job.width,height:job.height});
      try{
        var opt=handaasChartOption(job.spec, job.width);
        if(!opt||typeof opt!=='object'){throw new Error('unsupported chart type');}
        chart.setOption(opt);
        var svg=chart.renderToSVGString();
        if(!svg||String(svg).indexOf('<svg')<0){throw new Error('empty svg');}
        out.push(svg);
      }finally{
        try{chart.dispose();}catch(ignored){}
      }
    }
  }catch(e){
    process.stderr.write('render');
    process.exit(3);
  }
  process.stdout.write(JSON.stringify(out));
});
"""
)


_CANVAS_RE = re.compile(r'<div class="chart-canvas" data-chart="([^"]+)" data-spec="([^"]*)"\s*></div>')
_ID_ATTR_RE = re.compile(r'(?<![\w-])id="([^"]*)"')
_URL_REF_RE = re.compile(r'(url\(["\']?)#([^"\')]+)')
_HREF_REF_RE = re.compile(r'(xlink:href|href)="#([^"]+)"')
_FIRST_SCRIPT_RE = re.compile(r'<script\b')

# Fixed, pre-approved failure descriptions keyed by the category the node
# runner writes to stderr. Raw stderr is never surfaced.
_NODE_FAILURE_DETAIL = {
    "load": "本地 ECharts 图表库无法被渲染进程加载",
    "parse": "图表渲染任务数据无法被渲染进程解析",
    "render": "静态图表 SVG 渲染失败",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def _prefix_svg_ids(svg: str, prefix: str) -> str:
    """Prefix every SVG id attribute and every url(#id)/href="#id" reference
    with ``prefix`` so static SVGs can never collide with the interactive
    ECharts SVG ids. Only attribute/reference contexts are rewritten — literal
    label text is never touched."""
    def rewrite_tag(match: re.Match[str]) -> str:
        tag = _ID_ATTR_RE.sub(lambda m: f'id="{prefix}{m.group(1)}"', match.group(0))
        tag = _URL_REF_RE.sub(lambda m: f'{m.group(1)}#{prefix}{m.group(2)}', tag)
        return _HREF_REF_RE.sub(lambda m: f'{m.group(1)}="#{prefix}{m.group(2)}"', tag)

    return re.sub(r"<[^>]+>", rewrite_tag, svg)


def _render_svg_batch(jobs: Sequence[Dict[str, Any]], vendor_path: pathlib.Path) -> List[str]:
    """Render all jobs in a single node subprocess; raise on any failure."""
    vendor = vendor_path.resolve()
    if not vendor.is_file():
        raise RuntimeError(f"缺少本地 ECharts 图表库：{vendor}；无法生成静态图表。")
    node = shutil.which("node")
    if not node:
        raise RuntimeError("生成静态图表需要 Node.js，但当前环境中找不到 node 可执行文件。")
    payload = json.dumps(jobs, ensure_ascii=False, separators=(",", ":"))
    try:
        result = subprocess.run(
            [node, "-e", _NODE_SSR_JS, str(vendor)],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("生成静态图表需要 Node.js，但当前环境中找不到 node 可执行文件。") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("静态图表渲染超时，无法生成图表报告。") from exc
    if result.returncode != 0:
        # Never surface raw stderr: only a fixed phase category + exit code.
        # The node script emits exactly one of 'load'/'parse'/'render'.
        category = (result.stderr or "").strip().splitlines()
        category = category[0].strip() if category else ""
        detail = _NODE_FAILURE_DETAIL.get(category, "未知原因")
        raise RuntimeError(f"静态图表渲染失败（node 退出码 {result.returncode}）：{detail}。")
    try:
        svgs = json.loads(result.stdout or "")
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError("静态图表渲染返回了无法解析的结果。") from exc
    if not isinstance(svgs, list) or len(svgs) != len(jobs) or not all(isinstance(s, str) and s.strip() for s in svgs):
        raise RuntimeError("静态图表渲染结果不完整或为空，无法生成图表报告。")
    from chart_evidence import describe_svg
    svgs = [describe_svg(svg, job["spec"]) for svg, job in zip(svgs, jobs)]
    return svgs


def _inject_shared_head(document: str) -> str:
    """Insert frame CSS + CHART_OPTIONS_JS before the first <script> tag, so the
    option factory is defined before vendor/bootstrap execution."""
    inject = _FRAME_CSS + "\n" + "<script>" + CHART_OPTIONS_JS + "</script>"
    m = _FIRST_SCRIPT_RE.search(document)
    if m:
        return document[: m.start()] + inject + "\n" + document[m.start():]
    for anchor in ("</head>", "</body>"):
        pos = document.find(anchor)
        if pos != -1:
            return document[:pos] + inject + "\n" + document[pos:]
    return document + "\n" + inject


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def embed_static_charts(document: str, vendor_path: pathlib.Path | str) -> str:
    """Wrap every empty .chart-canvas in a static-first chart frame and inject
    the shared frame CSS + option factory. No-op (no Node needed) for documents
    without charts; raises RuntimeError instead of emitting blank charts."""
    if 'class="chart-frame"' in document:
        raise RuntimeError("报告已包含静态图表框架，不能重复嵌入。")
    total = document.count('<div class="chart-canvas"')
    if total == 0:
        return document
    matches = list(_CANVAS_RE.finditer(document))
    if total != len(matches):
        raise RuntimeError(
            f"报告包含 {total} 个图表容器，但仅 {len(matches)} 个为空占位，无法生成静态图表。"
        )
    jobs: List[Dict[str, Any]] = []
    frames = []
    for ordinal, match in enumerate(matches):
        chart_type = match.group(1)
        try:
            spec = json.loads(html.unescape(match.group(2)))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise RuntimeError(
                f"第 {ordinal + 1} 个图表（{chart_type}）的 data-spec 无法解析，不能生成静态图表。"
            ) from exc
        if not isinstance(spec, dict) or spec.get("type") != chart_type:
            raise RuntimeError(
                f"第 {ordinal + 1} 个图表的 data-spec 与 data-chart 不一致，不能生成静态图表。"
            )
        is_gauge = chart_type == "gauge"
        frame = spec.get("frame") if spec.get("layout") == "portfolio" else None
        width, height, compact = frame or (360 if is_gauge else 984, 240 if is_gauge else 300, None)
        index = len(jobs)
        prefix = f"static-chart-{ordinal}-"
        jobs.append(dict(spec=spec, width=width, height=height, prefix=prefix))
        if compact is not None:
            jobs.append(dict(spec=spec, width=compact, height=height, prefix=prefix + "compact-"))
        frames.append((index, height if frame else None, compact))
    svgs = _render_svg_batch(jobs, pathlib.Path(vendor_path))
    chunks: List[str] = []
    last = 0
    for match, (index, height, compact) in zip(matches, frames):
        chunks.append(document[last:match.start()])
        job = jobs[index]
        svg = _prefix_svg_ids(svgs[index], job["prefix"])
        attrs = f' style="--chart-height:{height}px"' if height is not None else ""
        if compact is None:
            layers = f'<div class="chart-static">{svg}</div>'
        else:
            small = _prefix_svg_ids(svgs[index + 1], jobs[index + 1]["prefix"])
            attrs += ' data-compact'
            layers = (f'<div class="chart-static chart-static-wide">{svg}</div>'
                      f'<div class="chart-static chart-static-compact">{small}</div>')
        chunks.append(
            f'<div class="chart-frame" data-chart-state="static"{attrs}>'
            f'{layers}{match.group(0)}<p class="chart-status" aria-live="polite"></p></div>'
        )
        last = match.end()
    chunks.append(document[last:])
    return _inject_shared_head("".join(chunks))
