'use strict';
const $ = (selector, root=document) => root.querySelector(selector);
let latest=null, networkArgs=null, trashOffset=0, authenticated=false;
const archivePageSize=25;
let archiveOffset=0, archiveOutboxOffset=0, archiveBrowserTotal=0, archiveOutboxTotal=0;
let archiveRequest=0, archiveOutboxRequest=0, archivesLoaded=false, archiveOutboxLoaded=false;
let archiveDiscoveryOffset=0, archiveDiscoveryRequest=0, archiveDiscoveryLoaded=false;
function node(tag,text,className){const value=document.createElement(tag);if(text!==undefined)value.textContent=text;if(className)value.className=className;return value;}
function notice(text,error=false){const area=$('#notice');area.hidden=false;area.textContent=text;area.classList.toggle('error',error);}
function bytes(value){if(value===undefined)return '—';const units=['B','KB','MB','GB','TB'];let unit=0;while(value>=1024&&unit<4){value/=1024;unit++;}return (unit?value.toFixed(value<10?1:0):value)+' '+units[unit];}
function date(value){return new Date(value*1000).toLocaleDateString(undefined,{month:'short',day:'numeric'});}
function pausedCollections(status){return Array.isArray(status.paused)?status.paused:Object.keys(status.paused||{}).filter(id=>status.paused[id]);}
async function api(path,value){const response=await fetch(path,{method:value===undefined?'GET':'POST',headers:value===undefined?{}:{'Content-Type':'application/json'},body:value===undefined?undefined:JSON.stringify(value),credentials:'same-origin'});const result=await response.json();if(!response.ok){const error=Error(result.message||result.error||'Local request failed');error.status=response.status;throw error;}return result;}
async function action(name,args={},button){if(button)button.disabled=true;try{const {id}=await api('/api/actions',{action:name,args});let job;for(let attempts=0;attempts<600;attempts++){try{job=await api('/api/jobs/'+id);}catch(error){if(error.status&&error.status<500)throw error;if(name==='updates.install')notice('Syncslop is restarting to finish the accepted update.');await new Promise(resolve=>setTimeout(resolve,500));continue;}if(job.state==='done')return job.result;if(job.state==='failed')throw Error(job.result.message||job.result.error);await new Promise(resolve=>setTimeout(resolve,500));}throw Error('This operation is still running. Your request is saved; check its progress before retrying.');}catch(error){notice(error.message,true);throw error;}finally{if(button)button.disabled=false;}}
function page(name){document.querySelectorAll('[data-panel]').forEach(panel=>panel.hidden=panel.dataset.panel!==name);document.querySelectorAll('[data-page]').forEach(button=>{button.classList.toggle('active',button.dataset.page===name);if(button.dataset.page===name)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');});if(name==='archives'&&authenticated){if(!archivesLoaded)loadArchives();if(!archiveOutboxLoaded)loadArchiveOutbox();if(!archiveDiscoveryLoaded)loadArchiveDiscovery();}}
document.querySelectorAll('[data-page],[data-go]').forEach(button=>button.addEventListener('click',()=>page(button.dataset.page||button.dataset.go)));
function row(title,detail){const element=node('div',undefined,'row'),info=node('div');info.append(node('div',title,'path'),node('p',detail));element.append(info);return element;}
function empty(root,text){root.replaceChildren(node('p',text));}
function button(text,handler,className='secondary'){const value=node('button',text,className);value.addEventListener('click',()=>Promise.resolve(handler(value)).catch(()=>{}));return value;}
function renderPeers(status){const root=$('#peers'),entries=Object.entries(status.peers||{});if(!entries.length)return empty(root,'No other devices paired yet.');root.replaceChildren();for(const [id,peer]of entries){const waiting=peer.waiting||peer.pending;const item=row(peer.name||'Device '+id.slice(0,6),`${peer.pending||0} waiting · ${peer.received||0} received · ${peer.applied||0} applied`);item.append(node('span',waiting?'Waiting for device':'Connected','pill'+(waiting?' waiting':'')));root.append(item);}}
function peerName(id,status=latest){return id===status?.device_id?'This device':status?.peers?.[id]?.name||'Device '+String(id).slice(0,8);}
function archivePeerChoice(id,checked,status){
  const label=node('label',undefined,'checkbox archive-peer'),input=node('input'),copy=node('span');
  input.type='checkbox';input.value=id;input.checked=checked;
  copy.append(node('span',peerName(id,status)),node('small',id,'device-id'));
  label.append(input,copy);return label;
}
function renderFolders(status){
  const root=$('#folders'),signature=JSON.stringify([status.collections,Object.entries(status.peers||{}).map(([id,p])=>[id,p.name]),pausedCollections(status),status.progress]);
  if(root.contains(document.activeElement)||root.dataset.dirty==='true'||root.dataset.signature===signature)return;
  root.dataset.signature=signature;root.replaceChildren();
  for(const folder of status.collections||[]){
    const item=node('div',undefined,'card'),header=node('div',undefined,'section-row');header.append(node('h2',folder.id));
    const paused=pausedCollections(status).includes(folder.id);
    header.append(button(paused?'Resume':'Pause',async b=>{await action(paused?'sync.resume':'sync.pause',{collection:folder.id},b);root.dataset.signature='';await refresh();}));
    item.append(header,node('p',folder.root,'path'));
    const phase=status.progress?.[folder.id];
    item.append(node('p',phase?.phase==='blocked'?`Preparation needs attention · ${phase.blocked_path||folder.id}: ${phase.error||'Check available storage and folder access.'}`:phase?.phase==='scanning'?`Preparing files · ${phase.scanned} found`:paused?'Paused · incoming files wait here':'Files transfer after they have been prepared','muted'));
    const form=node('form',undefined,'folder-rules'),label=node('label','Skip these names or patterns, one per line'),area=node('textarea');
    area.rows=3;area.value=(folder.excludes||[]).join('\n');label.append(area);form.append(label);
    const modeLabel=node('label','Folder use'),mode=node('select');
    mode.setAttribute('aria-label','Folder use');
    for(const [value,text] of [['sync','Sync between devices and optionally archive'],['vault','Archive to vaults only']]){const option=node('option',text);option.value=value;mode.append(option);}
    mode.value=folder.mode||'sync';modeLabel.append(mode);form.append(modeLabel);
    const bridgeLabel=node('label',undefined,'archive-choice'),bridge=node('input');bridge.type='checkbox';bridge.checked=folder.sender_bridge!==false;
    bridgeLabel.append(bridge,node('span','Keep a sender bridge copy'));
    const bridgeHelp=node('p',undefined,'muted');
    const updateBridge=()=>{bridge.disabled=mode.value!=='vault';if(bridge.disabled)bridge.checked=true;bridgeHelp.textContent=bridge.checked?'Keeps a local transfer copy so prepared photos can reach the vault even after the originals are deleted. Uses additional storage.':'Sends directly from the original photos, without an extra sender copy. Keep originals unchanged until every chosen vault confirms receipt. Earlier bridge copies are retained under their existing rules.';};
    mode.addEventListener('change',updateBridge);bridge.addEventListener('change',updateBridge);updateBridge();form.append(bridgeLabel,bridgeHelp);
    const targets=node('fieldset',undefined,'archive-targets');targets.append(node('legend','Archive every captured version to'));
    const selected=new Set(folder.archive_targets||[]),peerIds=[...new Set([...Object.keys(status.peers||{}),...selected])];
    if(!peerIds.length)targets.append(node('p','Pair a device to choose a vault destination.','muted'));
    for(const id of peerIds)targets.append(archivePeerChoice(id,selected.has(id),status));
    form.append(targets,node('p','Each destination must allow this device under Archives → Allow archives on this device. Versions wait here until the vault confirms receipt.','muted'),node('button','Save folder settings'));
    form.addEventListener('input',()=>{form.dataset.dirty='true';root.dataset.dirty='true';});
    form.addEventListener('change',()=>{form.dataset.dirty='true';root.dataset.dirty='true';});
    form.addEventListener('submit',async event=>{event.preventDefault();try{
      const archive_targets=[...targets.querySelectorAll('input:checked')].map(input=>input.value);
      const savedInput=JSON.stringify([area.value,archive_targets,mode.value,bridge.checked]);
      const collections=latest.collections.map(value=>value.id===folder.id?{...value,excludes:area.value.split('\n').map(value=>value.trim()).filter(Boolean),archive_targets,mode:mode.value,sender_bridge:bridge.checked}:value);
      await action('settings.save',{collections},$('button',form));form.dataset.dirty=String(savedInput!==JSON.stringify([area.value,[...targets.querySelectorAll('input:checked')].map(input=>input.value),mode.value,bridge.checked]));root.dataset.dirty=String([...root.querySelectorAll('form')].some(value=>value.dataset.dirty==='true'));root.dataset.signature='';notice('Folder settings saved. Archive transfers still need a receipt from each destination.');await refresh();
    }catch{}});
    item.append(form);root.append(item);
  }
  $('#storage-root').textContent=status.syncslop_root;
}
function renderVaultSettings(status){
  const root=$('#vault-source-options'),form=$('#vault-sources-form');
  const signature=JSON.stringify([status.vault_sources,Object.entries(status.peers||{}).map(([id,p])=>[id,p.name])]);
  if(form.dataset.dirty!=='true'&&!form.contains(document.activeElement)&&root.dataset.signature!==signature){
    root.dataset.signature=signature;root.replaceChildren(node('legend','Devices allowed to deposit archives','sr-only'));
    const sources=new Set(status.vault_sources||[]),ids=[...new Set([...Object.keys(status.peers||{}),...sources])];
    if(!ids.length)root.append(node('p','Pair a device before allowing it to deposit archives.','muted'));
    for(const id of ids)root.append(archivePeerChoice(id,sources.has(id),status));
    $('#save-vault-sources').disabled=!ids.length;
  }
  const select=$('#archive-location'),selected=select.value;
  const optionsSignature=JSON.stringify(Object.entries(status.peers||{}).map(([id,p])=>[id,p.name]));
  if(select!==document.activeElement&&select.dataset.signature!==optionsSignature){
    select.dataset.signature=optionsSignature;select.replaceChildren(node('option','This device'));select.firstChild.value='';
    for(const id of Object.keys(status.peers||{})){const option=node('option',peerName(id,status));option.value=id;select.append(option);}
    if(selected&&!status.peers?.[selected]){const option=node('option',peerName(selected,status));option.value=selected;select.append(option);}
    select.value=selected;
  }
}
function renderArchiveSummary(status){
  if(status.engine_ready===false){$('#archive-outbox-summary').textContent='Reconnect storage to read archive receipt counts.';return;}
  const captured=status.archive_captured_count??0,pending=status.archive_pending_count??0,archived=status.archive_archived_count??0;
  $('#archive-outbox-summary').textContent=`${status.archive_discovery_pending_count||0} files waiting to prepare · ${captured} prepared versions · ${archived} received by all selected vaults · ${pending} still awaiting backup`;
}
function archiveIntegrity(record){
  const state=record.integrity;
  if(state==='corrupt')return 'Integrity check found damaged bytes. This copy needs repair.';
  if(state==='missing')return 'Saved receipt exists, but the stored file is missing.';
  const last=record.last_verified_at?'Last content verification: '+archiveTime(record.last_verified_at)+'.':'No recorded content verification date.';
  return last+(state==='needs_check'?' A content check is needed.':' Refreshing receipts does not run a new content check.');
}
async function loadArchiveDiscovery(){
  const request=++archiveDiscoveryRequest,root=$('#archive-discovery');
  $('#archive-discovery-refresh').disabled=true;$('#archive-discovery-prev').disabled=true;$('#archive-discovery-next').disabled=true;root.setAttribute('aria-busy','true');
  try{
    const result=await api('/api/archive-outbox?'+new URLSearchParams({offset:String(archiveDiscoveryOffset),limit:String(archivePageSize)}));if(request!==archiveDiscoveryRequest)return;
    const records=result.discovery_records||[],total=result.discovery_total??result.discovery_pending_count??0;archiveDiscoveryLoaded=true;
    if(!records.length)empty(root,'No files waiting to prepare on this page.');else{root.replaceChildren();for(const record of records){root.append(row(record.path,`${bytes(record.size)} · ${record.state==='source_unavailable'?'Original unavailable—this file has not been backed up.':record.error||'Waiting for a reachable vault. Keep the original.'}`));}}
    archivePagination('archive-discovery',archiveDiscoveryOffset,records.length,total);
  }catch(error){if(request!==archiveDiscoveryRequest)return;archiveDiscoveryLoaded=false;empty(root,'Could not load waiting photos: '+error.message);$('#archive-discovery-prev').disabled=archiveDiscoveryOffset===0;}
  finally{if(request===archiveDiscoveryRequest){root.removeAttribute('aria-busy');$('#archive-discovery-refresh').disabled=false;}}
}
function archiveTime(value){const parsed=new Date(Number(value)*1000);return Number.isFinite(parsed.getTime())?parsed.toLocaleString(): 'Time unavailable';}
function archiveProvenance(record){
  const info=node('div',undefined,'archive-provenance');
  info.append(node('p',`${bytes(record.size)} · captured ${archiveTime(record.captured_at)}`),node('p',`Source: ${peerName(record.source)} · Folder: ${record.collection||'Unknown'}`));
  const details=node('details',undefined,'archive-identifiers');details.append(node('summary','Version details'));
  for(const [label,value]of[['Source device',record.source],['Version',record.version_id],['SHA-256',record.digest]])details.append(node('p',`${label}: ${value||'Unavailable'}`,'path'));
  info.append(details);return info;
}
function archiveRestore(record,peer){
  const details=node('details',undefined,'archive-operation'),form=node('form'),label=node('label','Restore to a new file at this full path'),input=node('input');
  const resultArea=node('p',undefined,'muted');resultArea.hidden=true;resultArea.setAttribute('role','status');
  details.append(node('summary','Restore a copy'));input.type='text';input.name='target';input.required=true;input.autocomplete='off';input.placeholder='Full path to a new file';label.append(input);
  form.append(label,node('p','Choose an absolute file path outside Syncslop storage. Existing files are never overwritten. Restoring into a synced folder creates a new change.','muted'),node('button',peer?'Recover from this vault':'Restore new copy'),resultArea);
  form.addEventListener('submit',async event=>{event.preventDefault();try{
    const target=input.value.trim();if(!target){input.focus();return;}
    const args={id:record.id,target};if(peer)args.peer=peer;resultArea.hidden=false;resultArea.classList.remove('archive-error');resultArea.textContent='Restoring this version…';
    const result=await action('archive.restore',args,$('button',form));const message='Archive restored to '+(result.restored||result.target||target)+'.';resultArea.textContent=message;notice(message);
  }catch(error){resultArea.hidden=false;resultArea.classList.add('archive-error');resultArea.textContent=error.message;}});details.append(form);return details;
}
function archivePurge(record){
  const details=node('details',undefined,'archive-operation archive-purge'),form=node('form'),label=node('label','Type PURGE to confirm permanent deletion'),input=node('input');
  details.append(node('summary','Permanently delete this archive'));input.type='text';input.name='confirm';input.required=true;input.pattern='PURGE';input.autocomplete='off';input.spellcheck=false;input.setAttribute('aria-label','Type PURGE to permanently delete '+record.path);label.append(input);
  form.append(node('p','This removes this version from this vault permanently. Other vaults are unchanged. It cannot be undone, and the source will not automatically resend this purged archive.','muted'),label,node('button','Permanently delete archive','danger'));
  form.addEventListener('submit',async event=>{event.preventDefault();if(input.value!=='PURGE'){input.reportValidity();return;}try{
    await action('archive.purge',{record_ids:[record.id],confirm:'PURGE'},$('button',form));notice('Archive permanently deleted from this device.');await loadArchives();await refresh();
  }catch{}});details.append(form);return details;
}
function archivePagination(prefix,offset,length,total){
  $('#'+prefix+'-page').textContent=total?`${length?offset+1:0}–${Math.min(offset+length,total)} of ${total}`:'No versions';
  $('#'+prefix+'-prev').disabled=offset===0;$('#'+prefix+'-next').disabled=offset+length>=total||length===0;
}
async function loadArchives(){
  const request=++archiveRequest,peer=$('#archive-location').value,root=$('#archives'),state=$('#archive-browser-state');
  $('#archives-refresh').disabled=true;$('#archives-prev').disabled=true;$('#archives-next').disabled=true;root.setAttribute('aria-busy','true');state.classList.remove('archive-error');state.textContent='Loading stored versions…';
  $('#archive-location-help').textContent=peer?'Versions from this device stored on '+peerName(peer)+'. The vault must be reachable to browse or recover them. Permanent deletion is available only on the vault itself.':'Versions stored on this device, from permitted sources. Permanent deletion is available only here.';
  try{
    const query=new URLSearchParams({offset:String(archiveOffset),limit:String(archivePageSize)});if(peer)query.set('peer',peer);
    const result=await api('/api/archives?'+query);if(request!==archiveRequest)return;
    const records=result.records||[];archiveBrowserTotal=result.total??records.length;archivesLoaded=true;
    if(archiveOffset>=archiveBrowserTotal&&archiveOffset>0){archiveOffset=Math.max(0,Math.floor((archiveBrowserTotal-1)/archivePageSize)*archivePageSize);return await loadArchives();}
    if(!records.length)empty(root,peer?'No archived versions from this device on this vault.':'No archived versions stored on this device.');else{
      root.replaceChildren();for(const record of records){
        const item=node('article',undefined,'archive-record');item.append(node('h3',record.path||'Unknown path','path'),archiveProvenance(record));
        const available=record.available===true&&record.state==='retained';item.append(node('p',available?'Retained indefinitely on this vault':'Archive metadata retained; file bytes are unavailable','archive-availability'+(available?'':' archive-error')));
        item.append(node('p',archiveIntegrity(record),'muted'));
        if(available)item.append(archiveRestore(record,peer));if(!peer){item.append(button('Check file integrity',async b=>{const result=await action('archive.verify',{record_ids:[record.id],limit:1,max_bytes:record.size},b);await loadArchives();notice(result.checked_count?'File check finished. Review its integrity status.':'The file check is still pending.',!result.checked_count);},'secondary'),archivePurge(record));}root.append(item);
      }
    }
    state.textContent=`${archiveBrowserTotal} stored versions · loaded ${new Date().toLocaleTimeString()}`;
    archivePagination('archives',archiveOffset,records.length,archiveBrowserTotal);
  }catch(error){if(request!==archiveRequest)return;archivesLoaded=false;state.textContent='Could not load versions: '+error.message;state.classList.add('archive-error');empty(root,peer?'The selected vault could not be read. Check its connection, archive support, and receiving permissions.':'Archives could not be read. Reconnect this device storage and try again.');$('#archives-prev').disabled=archiveOffset===0;}
  finally{if(request===archiveRequest){root.removeAttribute('aria-busy');$('#archives-refresh').disabled=false;}}
}
function archiveReceipt(id,receipt){
  const labels={pending:'Waiting for receipt',archived:'Received by vault',purged:'Purged at vault',unsupported:'Vault not supported',paused:'Receiving paused',error:'Needs attention',source_unavailable:'Original unavailable'};
  const state=receipt.state||'pending',item=node('li',undefined,'archive-receipt'),header=node('div',undefined,'archive-receipt-heading');
  header.append(node('span',peerName(id),'path'),node('span',labels[state]||'Receipt not confirmed','pill'+(state==='archived'?'':' waiting')));item.append(header);
  if(state==='archived'&&receipt.received_at)item.append(node('p','Received '+archiveTime(receipt.received_at),'muted'));
  if(receipt.integrity)item.append(node('p',archiveIntegrity(receipt),'muted'));
  if(receipt.error)item.append(node('p',String(receipt.error),'archive-error'));
  if(state==='source_unavailable')item.append(node('p','The original changed or disappeared before this vault confirmed receipt. This version is not protected here. Restore the original bytes to retry.','muted'));
  if(state==='purged')item.append(node('p','Explicitly deleted at this vault. No retained copy is confirmed here.','muted'));
  if(state==='unsupported')item.append(node('p','This device has not confirmed vault support. This version is not archived there.','muted'));
  if(state==='paused')item.append(node('p','Allow this source under Archives on the destination to accept deposits.','muted'));
  if(state==='archived')item.append(button('Browse this vault',()=>{$('#archive-location').value=id;archiveOffset=0;return loadArchives();},'text-button'));
  return item;
}
async function loadArchiveOutbox(){
  const request=++archiveOutboxRequest,root=$('#archive-outbox');$('#archive-outbox-refresh').disabled=true;$('#archive-outbox-prev').disabled=true;$('#archive-outbox-next').disabled=true;root.setAttribute('aria-busy','true');
  try{
    const result=await api('/api/archive-outbox?'+new URLSearchParams({offset:String(archiveOutboxOffset),limit:String(archivePageSize)}));if(request!==archiveOutboxRequest)return;
    const records=result.records||[];archiveOutboxTotal=result.total??result.captured_count??records.length;archiveOutboxLoaded=true;
    if(!records.length)empty(root,'No discovered versions on this page. Select archive destinations for a folder to begin.');else{
      root.replaceChildren();for(const record of records){
        const item=node('article',undefined,'archive-record'),targets=Object.entries(record.targets||{}),received=targets.filter(([,value])=>value.state==='archived').length;
        item.append(node('h3',record.path||'Unknown path','path'),archiveProvenance(record),node('p',targets.length?`${received} of ${targets.length} vault receipts confirmed`:'No vault receipts confirmed','archive-availability'+(targets.length&&received===targets.length?'':' archive-waiting')));
        if(record.sender_bridge===false)item.append(node('p',record.source_available===false?'Direct sending · original unavailable. Only confirmed vault receipts protect this version.':'Direct sending · no sender bridge copy. Keep the original until every vault confirms receipt.','muted'));
        const list=node('ul',undefined,'archive-receipts');for(const [id,receipt]of targets)list.append(archiveReceipt(id,receipt));item.append(list);root.append(item);
      }
    }
    archivePagination('archive-outbox',archiveOutboxOffset,records.length,archiveOutboxTotal);
  }catch(error){if(request!==archiveOutboxRequest)return;archiveOutboxLoaded=false;empty(root,'Could not load archive receipts: '+error.message);$('#archive-outbox-prev').disabled=archiveOutboxOffset===0;}
  finally{if(request===archiveOutboxRequest){root.removeAttribute('aria-busy');$('#archive-outbox-refresh').disabled=false;}}
}
$('#vault-sources-form').addEventListener('change',event=>{event.currentTarget.dataset.dirty='true';});
$('#vault-sources-form').addEventListener('submit',async event=>{event.preventDefault();const form=event.currentTarget;try{
  const vault_sources=[...$('#vault-source-options').querySelectorAll('input:checked')].map(input=>input.value);
  await action('settings.save',{vault_sources},$('#save-vault-sources'));form.dataset.dirty=String(JSON.stringify(vault_sources)!==JSON.stringify([...$('#vault-source-options').querySelectorAll('input:checked')].map(input=>input.value)));$('#vault-source-options').dataset.signature='';notice('Archive receiving permissions saved. Existing archives remain retained.');await refresh();
}catch{}});
$('#archive-location').addEventListener('change',()=>{archiveOffset=0;loadArchives();});
$('#archives-refresh').addEventListener('click',()=>loadArchives());
$('#archive-discovery-refresh').addEventListener('click',()=>loadArchiveDiscovery());
$('#archive-discovery-prev').addEventListener('click',()=>{archiveDiscoveryOffset=Math.max(0,archiveDiscoveryOffset-archivePageSize);loadArchiveDiscovery();});
$('#archive-discovery-next').addEventListener('click',()=>{archiveDiscoveryOffset+=archivePageSize;loadArchiveDiscovery();});
$('#archive-outbox-refresh').addEventListener('click',()=>loadArchiveOutbox());
$('#archives-prev').addEventListener('click',()=>{archiveOffset=Math.max(0,archiveOffset-archivePageSize);loadArchives();});
$('#archives-next').addEventListener('click',()=>{archiveOffset+=archivePageSize;loadArchives();});
$('#archive-outbox-prev').addEventListener('click',()=>{archiveOutboxOffset=Math.max(0,archiveOutboxOffset-archivePageSize);loadArchiveOutbox();});
$('#archive-outbox-next').addEventListener('click',()=>{archiveOutboxOffset+=archivePageSize;loadArchiveOutbox();});
function renderRecovery(status){const approvals=$('#deletion-approvals');if(!(status.held_deletions||[]).length)empty(approvals,'No deletion batches awaiting approval.');else{approvals.replaceChildren();for(const batch of status.held_deletions){const item=row(batch.collection,`${batch.deletions.length} deletions paused for review`);const detail=node('details'),summary=node('summary','Review exact paths');detail.append(summary);for(const value of batch.deletions)detail.append(node('p',value.path,'path'));item.firstChild.append(detail);item.append(button('Approve these deletions',async b=>{if(!confirm('Apply these exact deletions? Recoverable files will be kept in local trash.'))return;await action('deletions.approve',{id:batch.id},b);await refresh();}));approvals.append(item);}}
const conflicts=$('#conflicts');if(!(status.conflicts||[]).length)empty(conflicts,'No conflicting files.');else{conflicts.replaceChildren();for(const conflict of status.conflicts){const item=row(conflict.path,'Both versions are preserved until you choose.');const controls=node('div',undefined,'actions'),select=node('select');select.setAttribute('aria-label','Version to keep for '+conflict.path);for(const version of conflict.versions){const option=node('option',`${version.kind==='deleted'?'Deletion':bytes(version.size)} · ${version.origin===status.device_id?'This device':'Device '+version.origin.slice(0,6)}`);option.value=version.id;select.append(option);}controls.append(select,button('Keep selected',async b=>{await action('conflict.resolve',{collection:conflict.collection,path:conflict.path,version_id:select.value},b);await refresh();}));item.append(controls);conflicts.append(item);}}
const trash=$('#trash');if(!(status.trash||[]).length)empty(trash,'No retained files on this page.');else{trash.replaceChildren();for(const record of status.trash){const item=row(record.path,`${bytes(record.size)} · deleted ${date(record.deleted_at)} · expires ${date(record.expires_at)}`),controls=node('div',undefined,'actions');controls.append(button('Restore',async b=>{await action('trash.restore',{id:record.id},b);notice('File restored. It will sync to the other device when reachable.');await refresh();}),button('Delete copy',async b=>{if(!confirm('Delete this recovery copy from local trash?'))return;await action('trash.purge',{record_ids:[record.id],expired_only:false},b);await refresh();},'danger'));item.append(controls);trash.append(item);}}const count=status.trash_count||status.trash?.length||0;$('#trash-page').textContent=count?`${trashOffset+1}–${Math.min(trashOffset+(status.trash||[]).length,count)} of ${count}`:'';$('#trash-prev').disabled=trashOffset===0;$('#trash-next').disabled=trashOffset+100>=count;}
function render(status){
  latest=status;$('#device-name').textContent=status.device_name||'This device';
  const peers=Object.values(status.peers||{}),collections=status.collections||[],archivePending=status.archive_pending_count||0;
  const pending=peers.reduce((sum,peer)=>sum+(peer.pending||0),0)+(status.pending_apply||0);
  const scanning=Object.values(status.progress||{}).some(value=>value.phase==='scanning'||value.phase==='not-scanned');
  const needsAttention=Boolean(status.runtime_error)||Boolean(status.archive_discovery_unavailable_count)||Object.keys(status.local_errors||{}).length>0||Object.values(status.progress||{}).some(value=>value.phase==='blocked');
  const paused=pausedCollections(status),allPaused=collections.length>0&&paused.length===collections.length;
  const waiting=peers.some(peer=>peer.waiting||peer.pending);
  $('#pending-count').textContent=pending;$('#bridge-size').textContent=bytes(status.bridge_bytes);$('#trash-count').textContent=status.trash_count??status.trash?.length??0;
  $('#pause-all').textContent=!collections.length?'No synced folders':allPaused?'Resume sync':'Pause sync';
  $('#scan-progress').hidden=!scanning;$('#state-dot').classList.toggle('waiting',waiting||archivePending>0||allPaused||needsAttention);
  $('#sync-state').textContent=needsAttention?'Sync needs attention':allPaused?'Sync paused':!collections.length?'Archive vault ready':scanning?'Preparing your folders':status.conflict_count||status.conflicts?.length?'Versions need your choice':status.held_deletion_count||status.held_deletions?.length?'Deletions need approval':archivePending?'Photos waiting for backup':waiting?'Waiting for the other device':peers.length?(collections.length&&collections.every(value=>value.mode==='vault')?'Backup queue is clear':'Your devices are caught up'):'Ready to connect a device';
  $('#sync-detail').textContent=needsAttention?'Some files need attention. Check missing originals, folder access, and available storage. Open Archives for backup details.':scanning?'Files are being checked and prepared for transfer. You can keep using this app.':allPaused?'Transfers will continue when you resume. Keep original photos used for direct sending.':!collections.length?'Allowed devices may deposit versions here. Open Archives to manage receiving and stored copies.':archivePending?`${archivePending} discovered versions still need vault receipts. Open Archives to see each destination. For direct sending, keep the original photos until all receipts are confirmed.`:waiting?'Pending files stay in the local bridge until another device is reachable.':peers.length?'No transfers are currently pending. Check Archives for confirmed vault receipts.':'Choose your network and pair a phone or laptop.';
  renderPeers(status);renderFolders(status);renderRecovery(status);renderVaultSettings(status);renderArchiveSummary(status);renderAvailability(status);
}
async function refresh(){try{const status=await api('/api/status'+(trashOffset?'?offset='+trashOffset:''));authenticated=true;$('#signed-out').hidden=true;render(status);}catch(error){if(!authenticated){$('#signed-out').hidden=false;document.querySelectorAll('[data-panel]').forEach(panel=>panel.hidden=true);}else notice('Local app is restarting or stopped. Reopen Syncslop if it does not return.',true);}}
function renderAvailability(status){const missing=status.engine_ready===false;$('#retry-storage').hidden=!missing;$('#pause-all').disabled=missing||!(status.collections||[]).length;$('#create-pairing').disabled=missing;if(missing){$('#sync-state').textContent='Waiting for this device storage';$('#sync-detail').textContent=status.runtime_error||'Reconnect the drive or storage card, then retry. Saved changes remain protected.';$('#pending-count').textContent='—';$('#bridge-size').textContent='—';$('#trash-count').textContent='—';empty($('#trash'),'Reconnect storage to view recovery files.');}}
$('#retry-storage').addEventListener('click',async event=>{try{const result=await action('sync.retry',{},event.target);if(!result.engine_ready)notice(result.message||'Storage is still unavailable.',true);await refresh();}catch{}});
$('#pause-all').addEventListener('click',async event=>{try{await action(event.target.textContent.startsWith('Resume')?'sync.resume':'sync.pause',{},event.target);await refresh();}catch{}});
$('#purge-expired').addEventListener('click',async event=>{try{await action('trash.purge',{expired_only:true},event.target);await refresh();}catch{}});
$('#trash-prev').addEventListener('click',()=>{trashOffset=Math.max(0,trashOffset-100);refresh();});$('#trash-next').addEventListener('click',()=>{trashOffset+=100;refresh();});
$('#add-folder').addEventListener('submit',async event=>{event.preventDefault();try{const form=new FormData(event.target);await action('settings.save',{collections:[...latest.collections,{id:form.get('id'),root:form.get('root'),excludes:[],archive_targets:[]}]},$('button',event.target));event.target.reset();notice('Folder added. Add its shared name on the other device too.');await refresh();}catch{}});
function networkChoice(){const choice=$('input[name=choice]:checked').value;$('#existing-network').hidden=choice!=='existing';$('#headscale-options').hidden=!['connect','host'].includes(choice);$('#host-options').hidden=choice!=='host';$('#apply-network').hidden=true;$('#network-plan').hidden=true;}
document.querySelectorAll('input[name=choice]').forEach(input=>input.addEventListener('change',networkChoice));
function networkResult(result){const root=$('#network-result');root.replaceChildren(node('p',result.phase==='ready'?'Network ready. Continue with pairing.':result.error||'Saved progress. Complete the steps below, then apply setup again.'));for(const value of result.actions||[]){root.append(node('p',value.message||value.description||value.kind));const link=value.url||value.auth_url||value.login_url;if(link&&/^https:\/\//.test(link)){const anchor=node('a','Open sign-in page');anchor.href=link;anchor.target='_blank';anchor.rel='noreferrer noopener';root.append(anchor);}}}
$('#network-form').addEventListener('submit',async event=>{event.preventDefault();const form=new FormData(event.target),choice=form.get('choice');networkArgs={choice,server_url:form.get('server_url'),device_address:form.get('device_address'),local_network:form.has('local_network'),allow_install:['connect','host'].includes(choice),allow_login:['connect','host'].includes(choice),allow_host:choice==='host',replace_existing_login:form.has('replace_existing_login'),public_ip:form.get('public_ip'),public_ports_confirmed:form.has('public_ports_confirmed')};try{const plan=await action('network.plan',networkArgs,$('button',event.target));const root=$('#network-plan');root.replaceChildren();for(const step of plan.steps||[])root.append(node('p',step.description||step));for(const blocker of plan.blockers||[])root.append(node('p',blocker.description||blocker.message));if(!(plan.steps||[]).length&&!(plan.blockers||[]).length)root.append(node('p','Use the current network without replacing its settings.'));root.hidden=false;$('#apply-network').hidden=Boolean(plan.blockers?.length);}catch{}});
$('#apply-network').addEventListener('click',async event=>{try{const result=await action('network.apply',networkArgs,event.target);networkResult(result);await refresh();}catch{}});
$('#join-network').addEventListener('submit',async event=>{event.preventDefault();try{const form=new FormData(event.target);const result=await action('network.join',{code:form.get('code').trim(),replace_existing_login:form.has('replace_existing_login')},$('button',event.target));networkResult(result);await refresh();}catch{}});
$('#create-network-invite').addEventListener('click',async event=>{try{const result=await action('network.invite',{},event.target);$('#network-invite-code').value=result.code;$('#network-server-address').textContent=result.server_url;$('#network-invitation').hidden=false;}catch{}});
$('#approve-network').addEventListener('submit',async event=>{event.preventDefault();try{const result=await action('network.approve',{auth_id:new FormData(event.target).get('auth_id').trim()},$('button',event.target));if(result.approved){event.target.reset();notice('Device registration approved. Return to that device and pair its folders.');}}catch{}});
$('#copy-network-invite').addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('#network-invite-code').value);notice('Network invitation copied.');}catch{$('#network-invite-code').select();notice('Select and copy this network invitation.');}});
$('#create-pairing').addEventListener('click',async event=>{try{const result=await action('pairing.create',{},event.target);$('#invite-code').value=result.code;$('#invitation').hidden=false;}catch{}});
$('#join-pairing').addEventListener('submit',async event=>{event.preventDefault();try{const result=await action('pairing.import',{code:new FormData(event.target).get('code').trim()},$('button',event.target));$('#reply-code').value=result.reply;$('#reply').hidden=false;await refresh();}catch{}});
$('#confirm-pairing').addEventListener('submit',async event=>{event.preventDefault();try{await action('pairing.confirm',{code:new FormData(event.target).get('code').trim()},$('button',event.target));event.target.reset();notice('Devices paired. Files will merge when both devices are reachable.');await refresh();}catch{}});
for(const [buttonId,codeId]of[['copy-invite','invite-code'],['copy-reply','reply-code']])$('#'+buttonId).addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('#'+codeId).value);notice('Pairing code copied.');}catch{$('#'+codeId).select();notice('Select and copy this pairing code.');}});
function showUpdate(result,args={}){const root=$('#update-status');root.replaceChildren(node('p',result.message||'Selected release verified.'));if(result.available)root.append(button('Install verified update',async b=>{await action('updates.install',args,b);notice('Installing update. Reopen Syncslop after its startup check.');}));}
$('#check-updates').addEventListener('click',async event=>{try{showUpdate(await action('updates.check',{},event.target));}catch{}});
$('#update-channel').addEventListener('submit',async event=>{event.preventDefault();try{const args={channel_url:new FormData(event.target).get('url')};showUpdate(await action('updates.check',args,$('button',event.target)),args);}catch{}});
$('#upload-update').addEventListener('submit',async event=>{event.preventDefault();const submit=$('button',event.target);submit.disabled=true;try{const form=new FormData(event.target),metadata=form.get('metadata'),bundle=form.get('bundle');if(!metadata.size||metadata.size>65536||!bundle.size||bundle.size>32*1024*1024)throw Error('Choose release information under 64 KB and its app bundle under 32 MB.');const staged=await action('updates.stage',{metadata:JSON.parse(await metadata.text())});const response=await fetch('/api/update-upload/'+staged.upload_id,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:bundle,credentials:'same-origin'});if(!response.ok)throw Error('The update upload was interrupted. Select the files again.');const args={upload_id:staged.upload_id};showUpdate(await action('updates.check',args),args);}catch(error){notice(error.message,true);}finally{submit.disabled=false;}});
async function boot(){const fragment=new URLSearchParams(location.hash.slice(1)),ticket=fragment.get('ticket');if(ticket){history.replaceState(null,'',location.pathname);try{await api('/api/session',{ticket});}catch(error){notice(error.message,true);}}await refresh();setInterval(()=>{if(!document.hidden)refresh();},5000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});}boot();
