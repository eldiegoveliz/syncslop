"""Authenticated bounded HTTP/TLS transfer with persistent object checkpoints.

HTTP is allowed on loopback and explicitly configured VPN overlay addresses.
LAN transport requires HTTPS with normal CA validation or an explicit SHA256
certificate pin. HMAC authentication signs requests and responses independently
of transport encryption; replay nonces survive engine restarts.
"""
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid

from peer_store import CHUNK_BYTES, MAX_METADATA_BYTES, MAX_VERSIONS, PeerError, PeerRejectedError, PeerCapacityError, PeerSourceUnavailable, SHA, canonical, identifier, digest_file


PAIRING_PATH = '/v1/pair'


def request_signature(key, method, path, device, timestamp, nonce, body):
    message = canonical([method,path,device,str(timestamp),nonce,hashlib.sha256(body).hexdigest()])
    return hmac.new(key,message,hashlib.sha256).hexdigest()


def response_signature(key, nonce, status, body):
    return hmac.new(key,canonical([nonce,status,hashlib.sha256(body).hexdigest()]),hashlib.sha256).hexdigest()


def _overlay_address(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address in ipaddress.ip_network('100.64.0.0/10') or address in ipaddress.ip_network('fd7a:115c:a1e0::/48')


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == 'localhost'


def _json(body):
    try:
        value = json.loads(body)
    except (ValueError,UnicodeError) as error:
        raise PeerError('Invalid protocol JSON') from error
    if not isinstance(value,dict):
        raise PeerError('Protocol request must be an object')
    return value


def _refusals(value, identities):
    """Validate a peer's list of declined versions against those exchanged."""
    if not isinstance(value,list) or len(value)>MAX_VERSIONS:
        raise PeerError('Invalid refusal list')
    result={}
    for item in value:
        if not isinstance(item,dict) or item.get('id') not in identities or item.get('reason') not in ('excluded','unavailable'):
            raise PeerError('Invalid refusal list')
        result[item['id']]=item['reason']
    return result


def payload_request(path):
    return path.startswith(('/v1/object/', '/v1/archive/object/', '/v1/archive/content/'))


class PeerClient:
    def __init__(self, engine, peer_id):
        self.engine, self.peer_id = engine,peer_id
        if peer_id not in engine.store.peers:
            raise PeerError('Unknown paired peer')
        self.peer = engine.store.peers[peer_id]
        self.key = self.peer['key']
        self.url = urlsplit(self.peer.get('url',''))
        if self.url.scheme not in ('http','https') or not self.url.hostname or self.url.username or self.url.password or self.url.path not in ('','/') or self.url.query or self.url.fragment:
            raise PeerError('Invalid peer URL')
        if self.url.scheme == 'http' and not _loopback(self.url.hostname):
            if self.peer.get('transport') != 'vpn' or not _overlay_address(self.url.hostname):
                raise PeerError('LAN peers require HTTPS; HTTP requires an explicit VPN overlay address')
        self.pin = self.peer.get('tls_fingerprint')
        if self.pin is not None and (self.url.scheme != 'https' or not isinstance(self.pin,str) or not SHA.fullmatch(self.pin)):
            raise PeerError('Invalid TLS certificate pin')
        self.timeout = min(15,max(1,float(self.peer.get('timeout',15))))
        self._remote_waiting = False
        self._partial = False
        self._refused = 0

    def request(self, method, path, body=b'', *, json_result=True):
        if self.engine._cancel.is_set():
            raise PeerError('Transfer cancelled; durable work remains pending')
        timestamp,nonce = int(time.time()),uuid.uuid4().hex
        headers = {'Content-Length':str(len(body)),'Content-Type':'application/octet-stream',
            'X-Syncslop-Device':self.engine.device_id,'X-Syncslop-Time':str(timestamp),'X-Syncslop-Nonce':nonce,
            'X-Syncslop-Signature':request_signature(self.key,method,path,self.engine.device_id,timestamp,nonce,body)}
        if self.url.scheme == 'https':
            context = ssl.create_default_context()
            if self.pin:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            connection = http.client.HTTPSConnection(self.url.hostname,self.url.port or 443,timeout=self.timeout,context=context)
        else:
            connection = http.client.HTTPConnection(self.url.hostname,self.url.port or 80,timeout=self.timeout)
        started = time.monotonic()
        try:
            connection.connect()
            if self.pin:
                certificate = connection.sock.getpeercert(binary_form=True)
                if not hmac.compare_digest(hashlib.sha256(certificate).hexdigest(),self.pin):
                    raise PeerError('Peer TLS certificate pin does not match')
            connection.request(method,path,body=body,headers=headers)
            response = connection.getresponse()
            limit = MAX_METADATA_BYTES if json_result else CHUNK_BYTES
            value = response.read(limit+1)
            if len(value) > limit or not hmac.compare_digest(response.getheader('X-Syncslop-Response',''),response_signature(self.key,nonce,response.status,value)):
                raise PeerError('Unauthenticated or oversized peer response')
            if response.status != 200:
                error = _json(value).get('error')
                if error == 'PeerCapacityError':
                    raise PeerCapacityError('Peer storage is full; file remains pending')
                if response.status == 400 and error == 'PeerError':
                    raise PeerRejectedError('Peer rejected request metadata')
                raise PeerError('Peer rejected request')
            result = _json(value) if json_result else value
            if payload_request(path):
                sending = method == 'PUT'
                self.engine.record_payload('sent' if sending else 'received', len(body if sending else value), started)
            return result
        except (http.client.HTTPException,ssl.SSLError) as error:
            raise PeerError('Peer transfer interrupted') from error
        finally:
            connection.close()

    def _push(self, collections):
        with self.engine.lock:
            versions = self.engine.store.pending(self.peer_id,collections=collections,advance=True)
        if not versions:
            return 0
        refusals=[]
        offered=self._offer(versions,refusals)
        self._record_refusals(refusals)
        return sum(self._deliver(batch,result) for batch,result in offered)

    def _offer(self, versions, refusals):
        """Offer versions and leave out only those this peer declines.

        Current peers name each declined version. Older peers reject the whole
        offer, so split only that explicit authenticated rejection, never a
        network failure or malformed response. Each half shrinks: at most
        2*MAX_VERSIONS-1 offers.
        """
        try:
            result=self.request('POST','/v1/offer',canonical({'versions':versions,'partial':True}))
        except PeerRejectedError:
            if len(versions)==1:
                refusals.append((versions[0]['id'],'rejected'))
                return []
            middle=len(versions)//2
            return self._offer(versions[:middle],refusals)+self._offer(versions[middle:],refusals)
        declined=_refusals(result.get('refused',[]),{v['id'] for v in versions})
        refusals.extend(declined.items())
        accepted=[v for v in versions if v['id'] not in declined]
        return [(accepted,result)] if accepted else []

    def _record_refusals(self, refusals):
        if not refusals:
            return
        if any(reason=='rejected' for identity,reason in refusals):
            # Prove the peer still accepts this pairing before blaming a file.
            self.request('GET','/v1/hello')
        with self.engine.lock:
            self.engine.store.refuse(self.peer_id,refusals)
        self._refused+=len(refusals)

    def _deliver(self, versions, result):
        objects = {v['digest']:v for v in versions if v['kind']=='file'}
        failed = set()
        for wanted in sorted(result['missing'],key=lambda wanted:wanted['size']):
            digest,size,offset = wanted['digest'],wanted['size'],wanted['offset']
            if digest not in objects or objects[digest]['size'] != size or type(offset) is not int or not 0 <= offset <= size:
                raise PeerError('Peer requested an unoffered object')
            with self.engine.lock:
                if not self.engine.store.object_valid(digest,size):
                    raise PeerError('Outgoing immutable content is missing or corrupt')
                path = self.engine.store.object_path(digest)
            try:
                self._send_object(path,digest,size,offset)
            except PeerCapacityError:
                failed.add(digest)
        versions=[v for v in versions if v['kind']!='file' or v['digest'] not in failed]
        if not versions:
            return 0
        identities = [v['id'] for v in versions]
        with self.engine.lock:
            source_applied=self.engine.store.source_applied(versions)
        response = self.request('POST','/v1/commit',canonical({'ids':identities,'source_applied':source_applied}))
        if set(response['received']) != set(identities):
            raise PeerError('Peer receipt differs from sent versions')
        with self.engine.lock:
            self.engine.store.mark_receipts(self.peer_id,response['received'])
            if response.get('applied'):
                self.engine.store.mark_receipts(self.peer_id,response['applied'],True)
        if response.get('applied'):
            self.request('POST','/v1/notices',canonical({'ids':response['applied']}))
        return len(identities)

    def _send_object(self, path, digest, size, offset, *, archive=False):
        with open(path,'rb') as source:
            # Empty immutable files still need a verified complete object.
            first = True
            while offset < size or first and size == 0:
                first = False
                source.seek(offset)
                chunk = source.read(min(CHUNK_BYTES,size-offset))
                if not chunk and offset<size:
                    raise PeerError('Outgoing immutable content ended before expected size')
                endpoint = ('/v1/archive/object/' if archive else '/v1/object/')+digest+'?'+urlencode({'size':size,'offset':offset})
                response = self.request('PUT',endpoint,chunk)
                next_offset = response['offset']
                if type(next_offset) is not int or not 0 <= next_offset <= size or next_offset == offset and len(chunk):
                    raise PeerError('Peer upload made no progress')
                offset = next_offset
                self.engine.store.fault('transfer_chunk_sent')

    def _pull(self, collections):
        response = self.request('POST','/v1/changes',canonical({'collections':sorted(collections),
            'exclusions':self.engine.exclusions()}))
        versions = response['versions']
        self._remote_waiting=response.get('waiting',len(versions)==MAX_VERSIONS) is True
        if not isinstance(versions,list) or len(versions) > MAX_VERSIONS:
            raise PeerError('Peer version batch exceeds bounds')
        if response.get('applied'):
            with self.engine.lock:
                self.engine.store.mark_receipts(self.peer_id,response['applied'],True)
            self.request('POST','/v1/notices',canonical({'ids':response['applied']}))
        if not versions:
            return 0
        missing,refused = self.engine.offer_partial(self.peer_id,versions)
        if refused:
            if self._partial:
                self.request('POST','/v1/refusals',canonical({'refused':refused}))
                self._refused+=len(refused)
            # An older peer keeps these pending. That is honest, and its other
            # files still arrive because receipts name each accepted version.
            declined={item['id'] for item in refused}
            versions=[v for v in versions if v['id'] not in declined]
            if not versions:
                return 0
        failed=set()
        for wanted in sorted(missing,key=lambda wanted:wanted['size']):
            digest,size,offset = wanted['digest'],wanted['size'],wanted['offset']
            try:
                with self.engine.lock:
                    self.engine.store.require_space(size-offset)
                first = True
                while offset < size or first and size == 0:
                    first = False
                    endpoint = '/v1/object/'+digest+'?'+urlencode({'size':size,'offset':offset})
                    chunk = self.request('GET',endpoint,json_result=False)
                    if not chunk and offset < size:
                        raise PeerError('Peer object ended before expected size')
                    with self.engine.lock:
                        result = self.engine.store.upload(self.peer_id,digest,size,offset,chunk)
                    offset = result['offset']
                    self.engine.store.fault('transfer_chunk_received')
            except PeerCapacityError:
                failed.add(digest)
        self._remote_waiting=self._remote_waiting or bool(failed)
        versions=[v for v in versions if v['kind']!='file' or v['digest'] not in failed]
        if not versions:
            return 0
        identities = [v['id'] for v in versions]
        received = self.engine.accept(self.peer_id,identities)
        with self.engine.lock:
            source_applied=response.get('source_applied',[])
            if not set(source_applied)<=set(v['id'] for v in response['versions']):
                raise PeerError('Applied source IDs differ from offered versions')
            self.engine.store.mark_receipts(self.peer_id,[identity for identity in source_applied if identity in identities],True)
        response = self.request('POST','/v1/receipts',canonical({'ids':received['received'],'applied':False}))
        if response.get('recorded') != len(identities):
            raise PeerError('Peer failed to record durable receipts')
        return len(identities)

    def _archive_objects(self, records, missing):
        if not isinstance(missing,list) or len(missing)>MAX_VERSIONS:
            raise PeerError('Invalid archive object request')
        objects={record['digest']:record for record in records}
        failed={}
        for wanted in sorted(missing,key=lambda wanted:wanted['size']):
            digest,size,offset=wanted['digest'],wanted['size'],wanted['offset']
            if digest not in objects or objects[digest]['size']!=size or type(offset) is not int or not 0<=offset<=size:
                raise PeerError('Peer requested an unoffered archive object')
            try:
                candidates=[record for record in records if record['digest']==digest]
                for record in candidates:
                    try:
                        with self.engine.lock:
                            descriptor=self.engine.store.vault.source_file(record['id'])
                            direct=descriptor is not None and not descriptor['bridged']
                            if not direct:
                                if not self.engine.store.object_valid(digest,size):
                                    raise PeerSourceUnavailable('Outgoing archive content is missing or corrupt')
                                path=self.engine.store.object_path(digest)
                        if direct:
                            self._send_archive_source(record,offset)
                        else:
                            self._send_object(path,digest,size,offset,archive=True)
                        break
                    except PeerSourceUnavailable:
                        if record is candidates[-1]:
                            raise
            except PeerCapacityError:
                failed[digest]='error'
            except PeerSourceUnavailable:
                failed[digest]='source_unavailable'
        return failed

    def _send_archive_source(self, record, offset):
        first=True
        while offset<record['size'] or first and record['size']==0:
            first=False
            with self.engine.lock:
                chunk=self.engine.store.vault.source_chunk(record,offset)
            endpoint='/v1/archive/object/'+record['digest']+'?'+urlencode({'size':record['size'],'offset':offset})
            response=self.request('PUT',endpoint,chunk)
            next_offset=response['offset']
            if type(next_offset) is not int or not 0<=next_offset<=record['size'] or next_offset==offset and chunk:
                raise PeerError('Peer upload made no progress')
            offset=next_offset
            self.engine.store.fault('transfer_chunk_sent')

    def _push_archives(self, hello):
        vault=self.engine.store.vault
        reconciled_purges=reconciled_archives=0
        if hello.get('vault_version') != 1:
            # Previously verified custody is no longer supported after a peer
            # downgrade. Re-pin surviving source bytes and show this honestly.
            with self.engine.lock:
                vault.invalidate_capability(self.peer_id)
        if hello.get('vault_version') == 1:
            with self.engine.lock:
                checked=vault.receipt_batch(self.peer_id)
            if checked:
                result=self.request('POST','/v1/archive/receipts',canonical({'ids':checked}))
                groups=[result.get(state) for state in ('archived','purged','missing','corrupt')]
                for group in groups:
                    vault.ids(group)
                if sum(len(group) for group in groups)!=len(checked) or set(v for group in groups for v in group)!=set(checked):
                    raise PeerError('Invalid archive receipt reconciliation')
                with self.engine.lock:
                    integrity=result.get('integrity')
                    vault.state(self.peer_id,result['archived'],'archived',integrity=integrity)
                    vault.state(self.peer_id,result['purged'],'purged',integrity=integrity)
                    vault.state(self.peer_id,result['missing'],'error','Vault no longer has the acknowledged archive',integrity=integrity)
                    vault.state(self.peer_id,result['corrupt'],'error','Vault archive bytes are missing or changed; verification or repair is needed',integrity=integrity)
                reconciled_purges=len(result['purged'])
        # Only an authenticated live vault that accepts this source can cause
        # discovery metadata to become hashed transfer work. Preparation takes
        # the filesystem lock before the metadata lock itself.
        if hello.get('vault_version')==1 and hello.get('vault_accepting') is True:
            self.engine.prepare_vault_sources(self.peer_id)
        with self.engine.lock:
            records=vault.pending(self.peer_id,{name for name,value in self.engine.paused.items() if value})
            ids=[record['id'] for record in records]
            if not records:
                return {'archived':0,'purged':reconciled_purges}
            if hello.get('vault_version') != 1:
                vault.state(self.peer_id,ids,'unsupported','Peer does not support vault archives')
                return {'archived':0,'purged':0,'error':'unsupported'}
        ids=[record['id'] for record in records]
        try:
            # A remote commit may have succeeded before its response was lost.
            # Reconcile that receipt before consulting originals, which users
            # may already have moved or deleted after the remote commit.
            receipt=self.request('POST','/v1/archive/receipts',canonical({'ids':ids}))
            groups=[receipt.get(state) for state in ('archived','purged','missing','corrupt')]
            for group in groups:
                vault.ids(group)
            if sum(map(len,groups))!=len(ids) or set(identity for group in groups for identity in group)!=set(ids):
                raise PeerError('Invalid archive receipt reconciliation')
            with self.engine.lock:
                vault.state(self.peer_id,receipt['archived'],'archived',integrity=receipt.get('integrity'))
                vault.state(self.peer_id,receipt['purged'],'purged',integrity=receipt.get('integrity'))
            reconciled_archives=len(receipt['archived'])
            reconciled_purges+=len(receipt['purged'])
            done=set(receipt['archived'])|set(receipt['purged'])
            records=[record for record in records if record['id'] not in done]
            ids=[record['id'] for record in records]
            if not ids:
                return {'archived':reconciled_archives,'purged':reconciled_purges}
            if hello.get('vault_accepting') is not True:
                with self.engine.lock:
                    vault.state(self.peer_id,ids,'error','Vault receiving is disabled for this source')
                return {'archived':reconciled_archives,'purged':reconciled_purges,'error':'receiving-disabled'}
            result=self._push_archive_batch(records)
            result['archived']+=reconciled_archives
            result['purged']+=reconciled_purges
            return result
        except (OSError,PeerError,ValueError,KeyError,TypeError) as error:
            with self.engine.lock:
                vault.state(self.peer_id,ids,'error',type(error).__name__)
            return {'archived':reconciled_archives,'purged':reconciled_purges,'error':type(error).__name__}

    def _push_archive_batch(self, records):
        vault=self.engine.store.vault
        ids=[record['id'] for record in records]
        try:
            try:
                result=self.request('POST','/v1/archive/offer',canonical({'records':records}))
            except PeerRejectedError:
                if len(records)<=1:
                    raise
                # V1 rejects an entire offer when one record exceeds receiver
                # policy. Split only explicit authenticated rejections, never
                # network failures, bad signatures, storage, or malformed responses.
                # Each nonempty half shrinks: at most 2*MAX_VERSIONS-1 offers.
                middle=len(records)//2
                left=self._push_archive_batch(records[:middle])
                right=self._push_archive_batch(records[middle:])
                result={'archived':left['archived']+right['archived'],
                    'purged':left['purged']+right['purged']}
                if left.get('error') or right.get('error'):
                    result['error']=left.get('error') or right['error']
                return result
            failed=self._archive_objects(records,result['missing'])
            with self.engine.lock:
                for state in ('error','source_unavailable'):
                    failed_ids=[record['id'] for record in records if failed.get(record['digest'])==state]
                    if failed_ids:
                        vault.state(self.peer_id,failed_ids,state,'Peer storage is full' if state=='error' else 'Original archive source is missing or changed')
            records=[record for record in records if record['digest'] not in failed]
            ids=[record['id'] for record in records]
            if not ids:
                return {'archived':0,'purged':0,
                    'error':'source_unavailable' if 'source_unavailable' in failed.values() else 'PeerCapacityError'}
            response=self.request('POST','/v1/archive/commit',canonical({'ids':ids}))
            archived,purged=response['archived'],response['purged']
            vault.ids(archived); vault.ids(purged)
            if set(archived)&set(purged) or set(archived)|set(purged)!=set(ids):
                raise PeerError('Vault receipts differ from offered archive records')
            with self.engine.lock:
                vault.state(self.peer_id,archived,'archived',integrity=response.get('integrity'))
                vault.state(self.peer_id,purged,'purged',integrity=response.get('integrity'))
            return {'archived':len(archived),'purged':len(purged)}
        except (OSError,PeerError,ValueError,KeyError,TypeError) as error:
            with self.engine.lock:
                vault.state(self.peer_id,ids,'error',type(error).__name__)
            return {'archived':0,'purged':0,'error':type(error).__name__}

    def archive_list(self, limit, offset):
        response=self.request('GET','/v1/archive/list?'+urlencode({'limit':limit,'offset':offset}))
        records=response.get('records')
        if (not isinstance(records,list) or len(records)>limit or type(response.get('total')) is not int
                or response['total']<len(records) or response.get('limit')!=limit or response.get('offset')!=offset):
            raise PeerError('Invalid archive listing response')
        for record in records:
            if (not isinstance(record,dict) or record.get('source')!=self.engine.device_id
                    or not isinstance(record.get('version_id'),str) or not SHA.fullmatch(record['version_id'])
                    or record.get('id')!=self.engine.store.vault.identity(self.engine.device_id,record['version_id'])):
                raise PeerError('Invalid remote archive identity')
        return response

    def archive_restore(self, record_id, target):
        self.engine.store.vault.ids([record_id])
        response=self.request('GET','/v1/archive/record/'+record_id)
        record=self.engine.store.vault.validate(response['record'],self.engine.device_id)
        if record['id']!=record_id:
            raise PeerError('Remote archive differs from restore selection')
        store=self.engine.store
        temporary=store.staging/('restore-'+uuid.uuid4().hex)
        used=0
        try:
            with open(temporary,'xb') as output:
                offset=0
                while offset<record['size']:
                    chunk=self.request('GET','/v1/archive/content/'+record_id+'?'+urlencode({'offset':offset}),json_result=False)
                    if not chunk or offset+len(chunk)>record['size']:
                        raise PeerError('Remote archive returned an invalid content range')
                    with self.engine.lock:
                        store.require_space(len(chunk))
                        output.write(chunk)
                        used+=len(chunk)
                        store.adjust_usage(len(chunk))
                    offset+=len(chunk)
                output.flush(); os.fsync(output.fileno())
            if digest_file(temporary,self.engine._cancel)!=record['digest']:
                raise PeerError('Remote archive content digest differs')
            with self.engine.lock:
                return self.engine._restore_archive_file(record,temporary,target)
        finally:
            with self.engine.lock:
                if temporary.exists():
                    temporary.unlink()
                    store.adjust_usage(-used)

    def exchange(self):
        hello=self.request('GET','/v1/hello')
        offered=hello.get('collections')
        if hello.get('device_id')!=self.peer_id or hello.get('version')!=1 or not isinstance(offered,list) or len(offered)>1024:
            raise PeerError('Peer identity or capabilities do not match pairing')
        for collection in offered:
            identifier(collection,'remote collection ID')
        shared=self.engine.sync_collections()&set(offered)
        self._partial=hello.get('partial_offers')==1
        with self.engine.lock:
            self.engine.store.note_exclusions(self.peer_id,hello.get('exclusions'))
        with self.engine.lock,self.engine.store.db:
            capability={'collections':offered,'sampled_at':int(time.time()),
                'vault_version':hello.get('vault_version'),'vault_accepting':hello.get('vault_accepting') is True}
            self.engine._capabilities[self.peer_id]=capability
            self.engine.store.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('capabilities:'+self.peer_id,canonical(capability).decode()))
        archives=self._push_archives(hello)
        receipts = self._push(shared)
        received = self._pull(shared)
        result = self._apply_available()
        with self.engine.lock:
            applied_ids = self.engine.store.applied_ids(self.peer_id)
        if applied_ids:
            self.request('POST','/v1/receipts',canonical({'ids':applied_ids,'applied':True}))
            with self.engine.lock:
                self.engine.store.mark_notices(self.peer_id,applied_ids)
        with self.engine.lock:
            waiting = bool(self.engine.store.pending(self.peer_id,1,collections=shared))
            archive_waiting=self.engine.store.db.execute("SELECT 1 FROM vault_deliveries WHERE target=? AND state NOT IN ('archived','purged') LIMIT 1",(self.peer_id,)).fetchone() is not None
            archive_waiting=archive_waiting or bool(self.engine._vault_discovery_status(
                include_records=False,peer=self.peer_id)['discovery_pending_count'])
        return {'received':received,'receipts':receipts,'applied':result['applied'],'waiting':waiting or self._remote_waiting,
                'transfer_pending':(waiting or self._remote_waiting or archive_waiting) and bool(received or receipts or self._refused or archives.get('archived')),
                'refused':self._refused,
                'archives':archives,'archive_waiting':archive_waiting,
                'conflicts':result['conflicts'],'blocked':result['blocked'],
                'unshared_collections':sorted(set(self.engine.collections)-shared)}

    def _apply_available(self):
        return _apply_available(self.engine)


def _apply_available(engine):
    # A long local capture must not delay durable network receipts. The local
    # worker applies received heads when it next acquires the filesystem lock.
    if not engine._filesystem_lock.acquire(blocking=False):
        return {'applied':0,'conflicts':0,'blocked':0}
    try:
        return engine.apply_pending()
    finally:
        engine._filesystem_lock.release()


def deliver_pairing(endpoint, code, key, ticket, timeout=10):
    """Hand a pairing reply to the inviting device; True once it proves receipt."""
    url = urlsplit(endpoint['url'])
    pin = endpoint.get('tls_fingerprint')
    if url.scheme == 'https':
        if not pin:
            return False
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=timeout, context=context)
    else:
        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)
    try:
        connection.connect()
        if pin:
            certificate = connection.sock.getpeercert(binary_form=True)
            if not hmac.compare_digest(hashlib.sha256(certificate).hexdigest(), pin):
                return False
        connection.request('POST', PAIRING_PATH, body=canonical({'code': code}), headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        value = response.read(4097)
        if response.status != 200 or len(value) > 4096:
            return False
        expected = hmac.new(key, b'accepted:' + ticket.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(str(_json(value).get('proof', '')), expected)
    except (http.client.HTTPException, PeerError):
        return False
    finally:
        connection.close()


class _HTTPServer(ThreadingHTTPServer):
    # Close joins in-flight requests before the engine closes its one SQLite
    # connection. Each request has a bounded socket deadline.
    daemon_threads = False
    # Handshakes, headers, and bodies come from unauthenticated clients. They
    # run on the connection's own thread, against a total deadline, so none can
    # hold the listener or delay shutdown.
    tls_context = None
    socket_timeout = 15
    opening_deadline = 15
    body_deadline = 120
    max_connections = 128

    def __init__(self, *args, **kwargs):
        self._connections = {}
        self._connection_lock = threading.Lock()
        self._closing = False
        super().__init__(*args,**kwargs)

    def process_request(self, request, client_address):
        with self._connection_lock:
            accepted = not self._closing and len(self._connections) < self.max_connections
            if accepted:
                token = object()
                self._connections[token] = None
        if not accepted:
            self.shutdown_request(request)
            return
        request.settimeout(self.socket_timeout)
        try:
            thread = threading.Thread(target=self._serve_connection,args=(token,request,client_address),
                                      name='syncslop-peer-request',daemon=False)
            with self._connection_lock:
                self._connections[token] = [request,time.monotonic()+self.opening_deadline,thread]
            thread.start()
        except BaseException:
            with self._connection_lock:
                self._connections.pop(token,None)
            self.shutdown_request(request)
            raise

    def _serve_connection(self, token, request, client_address):
        try:
            if self.tls_context:
                request = self.tls_context.wrap_socket(request,server_side=True,do_handshake_on_connect=False)
                with self._connection_lock:
                    self._connections[token][0] = request
                request.do_handshake()
            self.finish_request(request,client_address)
        except (OSError,ValueError):
            pass  # A failed handshake or dropped client is not a service error.
        except Exception:
            self.handle_error(request,client_address)
        finally:
            self.shutdown_request(request)
            with self._connection_lock:
                self._connections.pop(token,None)

    def limit(self, request, seconds):
        """Set how long this connection may take; None once its request is complete."""
        with self._connection_lock:
            for entry in self._connections.values():
                if entry and entry[0] is request:
                    entry[1] = None if seconds is None else time.monotonic()+seconds

    def _interrupt(self, expired):
        with self._connection_lock:
            selected = [entry[0] for entry in self._connections.values() if entry and expired(entry[1])]
        for request in selected:
            try:
                # The plain socket call reaches a thread blocked inside TLS.
                socket.socket.shutdown(request,socket.SHUT_RDWR)
            except OSError:
                pass

    def service_actions(self):
        now = time.monotonic()
        self._interrupt(lambda deadline: deadline is not None and deadline <= now)

    def server_close(self):
        with self._connection_lock:
            self._closing = True
            threads = [entry[2] for entry in self._connections.values() if entry]
        super().server_close()
        for thread in threads:
            while thread is not threading.current_thread() and thread.is_alive():
                # Only complete requests are worth waiting for; clients retry
                # the rest. Repeat in case a socket was just being wrapped.
                self._interrupt(lambda deadline: deadline is not None)
                thread.join(0.2)


class PeerServer:
    def __init__(self, engine, host, port):
        self.engine,self.thread,self._closed = engine,None,False
        tls = engine.config.get('server_tls')
        if not _loopback(host) and not tls and not (engine.config.get('network_mode')=='vpn' and _overlay_address(host)):
            raise PeerError('Non-loopback server requires VPN overlay binding or TLS')
        if ':' in host:
            class IPv6Server(_HTTPServer):
                address_family = socket.AF_INET6
            server_type = IPv6Server
        else:
            server_type = _HTTPServer
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self,*args):
                pass

            def _handle(self):
                started = time.monotonic()
                key,nonce = None,''
                try:
                    self.server.limit(self.connection,self.server.body_deadline)
                    if self.headers.get('Transfer-Encoding'):
                        raise PeerError('Unbounded transfer encoding is not supported')
                    length = int(self.headers.get('Content-Length','0'))
                    maximum = CHUNK_BYTES if self.command=='PUT' else MAX_METADATA_BYTES
                    if not 0 <= length <= maximum:
                        raise PeerError('Request exceeds protocol bounds')
                    body = self.rfile.read(length)
                    if len(body) != length:
                        raise PeerError('Request body was interrupted')
                    self.server.limit(self.connection,None)
                    if self.command == 'POST' and self.path == PAIRING_PATH:
                        # The sender is not paired yet. The reply itself carries
                        # proof of the one-use invitation key.
                        receive = getattr(engine,'receive_pairing',None)
                        code = _json(body).get('code') if len(body) <= 20000 else None
                        if receive is None or not isinstance(code,str):
                            raise PeerError('Direct pairing is not available')
                        self._reply(200,canonical(receive(code)),'application/json',None,'')
                        return
                    peer = self.headers.get('X-Syncslop-Device','')
                    nonce = self.headers.get('X-Syncslop-Nonce','')
                    timestamp = int(self.headers.get('X-Syncslop-Time','0'))
                    with engine.lock:
                        if peer not in engine.store.peers:
                            raise PeerError('Unknown paired peer')
                        key = engine.store.peers[peer]['key']
                        signature = request_signature(key,self.command,self.path,peer,timestamp,nonce,body)
                        if not hmac.compare_digest(signature,self.headers.get('X-Syncslop-Signature','')):
                            raise PeerError('Authentication failed')
                        engine.store.nonce(peer,nonce,timestamp)
                    engine.note_contact(peer)
                    payload,content_type = owner.dispatch(peer,self.command,self.path,body)
                    replied = self._reply(200,payload,content_type,key,nonce)
                    if replied and payload_request(self.path):
                        sending = self.command == 'GET'
                        engine.record_payload('sent' if sending else 'received', len(payload if sending else body), started)
                except (PeerError,OSError,ValueError,KeyError,TypeError) as error:
                    # Bounded error identity excludes paths, keys and exception
                    # text while preserving a concrete rejected status.
                    self._reply(400,canonical({'error':type(error).__name__}),'application/json',key,nonce)

            def _reply(self, status, payload, content_type, key, nonce):
                try:
                    self.send_response(status)
                    self.send_header('Content-Type',content_type)
                    self.send_header('Content-Length',str(len(payload)))
                    self.send_header('Connection','close')
                    if key:
                        self.send_header('X-Syncslop-Response',response_signature(key,nonce,status,payload))
                    self.end_headers()
                    self.wfile.write(payload)
                    self.close_connection = True
                    return True
                except (BrokenPipeError,ConnectionResetError):
                    return False

            do_GET = _handle
            do_POST = _handle
            do_PUT = _handle

        context = None
        if tls:
            # Read the certificate first, so a bad one cannot leak a bound port.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(tls['cert_file'],tls['key_file'])
        self.http = server_type((host,port),Handler)
        self.http.tls_context = context
        address = self.http.server_address
        display = '['+host+']' if ':' in host else host
        self.url = ('https' if tls else 'http')+'://'+display+':'+str(address[1])

    def start(self):
        if not self.thread:
            self.thread = threading.Thread(target=self.http.serve_forever,name='syncslop-peer-http',daemon=True)
            self.thread.start()
        return self

    def __enter__(self):
        return self.start()

    def __exit__(self,*args):
        self.close()

    def close(self):
        if self._closed:
            return
        if self.thread:
            self.http.shutdown()
            self.thread.join(timeout=30)
        self.http.server_close()
        self._closed = True

    def dispatch(self, peer, method, endpoint, body):
        parsed = urlsplit(endpoint)
        path, query = parsed.path,parse_qs(parsed.query,strict_parsing=True)
        if method=='POST' and path=='/v1/commit' and not query:
            value=_json(body)
            with self.engine.lock:
                store=self.engine.store
                source_applied=value.get('source_applied',[])
                if not set(source_applied)<=set(value['ids']):
                    raise PeerError('Applied source IDs differ from offered versions')
                result=self.engine.accept(peer,value['ids'])
                store.mark_receipts(peer,source_applied,True)
            _apply_available(self.engine)
            with self.engine.lock:
                result['applied']=store.applied_ids(peer)
            return canonical(result),'application/json'
        with self.engine.lock:
            store = self.engine.store
            if method=='GET' and path=='/v1/hello' and not query:
                # Authentication happened before dispatch. A peer that has
                # returned should not wait out an old offline retry backoff.
                self.engine._retry.pop(peer,None)
                return canonical({'version':1,'device_id':self.engine.device_id,'collections':sorted(self.engine.sync_collections()),
                    'mode':self.engine.mode,'vault_version':1,'partial_offers':1,'exclusions':self.engine.exclusions(),
                    'vault_accepting':peer in store.vault.sources}),'application/json'
            if method=='POST' and path=='/v1/archive/offer' and not query:
                return canonical({'missing':store.vault.offer(peer,_json(body)['records'])}),'application/json'
            if method=='POST' and path=='/v1/archive/commit' and not query:
                return canonical(store.vault.accept(peer,_json(body)['ids'])),'application/json'
            if method=='POST' and path=='/v1/archive/receipts' and not query:
                return canonical(store.vault.receipts(peer,_json(body)['ids'])),'application/json'
            if method=='GET' and path=='/v1/archive/list' and set(query)=={'limit','offset'} and all(len(v)==1 for v in query.values()):
                limit,offset=int(query['limit'][0]),int(query['offset'][0])
                self.engine._pagination(limit,offset)
                return canonical(store.vault.list(limit,offset,peer)),'application/json'
            if method=='GET' and path.startswith('/v1/archive/record/') and not query:
                return canonical({'record':store.vault.get(path[len('/v1/archive/record/'):],peer)}),'application/json'
            if method=='GET' and path.startswith('/v1/archive/content/') and set(query)=={'offset'} and len(query['offset'])==1:
                record=store.vault.get(path[len('/v1/archive/content/'):],peer)
                offset=int(query['offset'][0])
                if not 0<=offset<=record['size'] or not store.object_valid(record['digest'],record['size']):
                    raise PeerError('Archived content is missing or corrupt')
                with open(store.object_path(record['digest']),'rb') as source:
                    source.seek(offset)
                    return source.read(CHUNK_BYTES),'application/octet-stream'
            if method=='PUT' and path.startswith('/v1/archive/object/') and set(query)=={'size','offset'} and all(len(v)==1 for v in query.values()):
                digest=path[len('/v1/archive/object/'):]
                size,offset=int(query['size'][0]),int(query['offset'][0])
                return canonical(store.upload(peer,digest,size,offset,body,archive=True)),'application/json'
            if method=='GET' and path=='/v1/changes' and not query:
                shared=self.engine.sync_collections()
                versions=store.pending(peer,collections=shared,advance=True)
                return canonical({'versions':versions,'applied':store.applied_ids(peer),
                    'source_applied':store.source_applied(versions),'waiting':store.pending_count(peer,collections=shared)>len(versions)}),'application/json'
            if method=='POST' and path=='/v1/changes' and not query:
                value=_json(body)
                store.note_exclusions(peer,value.get('exclusions'))
                collections=value['collections']
                if not isinstance(collections,list) or len(collections)>1024:
                    raise PeerError('Invalid collection capabilities')
                for collection in collections:
                    identifier(collection,'requested collection ID')
                shared=set(collections)&self.engine.sync_collections()
                versions=store.pending(peer,collections=shared,advance=True)
                return canonical({'versions':versions,'applied':store.applied_ids(peer),
                    'source_applied':store.source_applied(versions),'waiting':store.pending_count(peer,collections=shared)>len(versions)}),'application/json'
            if method=='POST' and path=='/v1/offer' and not query:
                value=_json(body)
                if value.get('partial') is True:
                    missing,refused=self.engine.offer_partial(peer,value['versions'])
                    return canonical({'missing':missing,'refused':refused}),'application/json'
                # An older sender needs one receipt for the whole offer. Never
                # acknowledge a file this device will not keep.
                return canonical({'missing':self.engine.offer(peer,value['versions'])}),'application/json'
            if method=='POST' and path=='/v1/refusals' and not query:
                value=_json(body)['refused']
                known=[item.get('id') for item in value if isinstance(item,dict)] if isinstance(value,list) else []
                known={identity for identity in known if isinstance(identity,str) and store.db.execute(
                    'SELECT 1 FROM versions WHERE id=?',(identity,)).fetchone()}
                refused=_refusals(value,known)
                store.refuse(peer,refused.items())
                return canonical({'recorded':len(refused)}),'application/json'
            if method=='POST' and path=='/v1/receipts' and not query:
                value = _json(body)
                if type(value.get('applied')) is not bool:
                    raise PeerError('Receipt application flag must be boolean')
                store.mark_receipts(peer,value['ids'],value['applied'])
                return canonical({'recorded':len(value['ids'])}),'application/json'
            if method=='POST' and path=='/v1/notices' and not query:
                value=_json(body)
                store.mark_notices(peer,value['ids'])
                return canonical({'recorded':len(value['ids'])}),'application/json'
            if path.startswith('/v1/object/') and method in ('GET','PUT') and set(query)=={'size','offset'} and all(len(v)==1 for v in query.values()):
                digest = path[len('/v1/object/'):]
                size,offset = int(query['size'][0]),int(query['offset'][0])
                if not SHA.fullmatch(digest) or size < 0 or offset < 0 or offset > size or size > store.max_object_bytes:
                    raise PeerError('Invalid object request')
                if method=='PUT':
                    allowed=self.engine.sync_collections()
                    offers=store.db.execute('''SELECT incoming.value FROM incoming_content JOIN incoming
                        ON incoming_content.peer=incoming.peer AND incoming_content.id=incoming.id
                        WHERE incoming_content.peer=? AND incoming_content.digest=? AND incoming_content.size=?''',
                        (peer,digest,size))
                    if not any(json.loads(raw)['collection'] in allowed for raw, in offers):
                        raise PeerError('Object is unavailable for ordinary synchronization')
                    return canonical(store.upload(peer,digest,size,offset,body)),'application/json'
                # An authenticated peer can only read immutable objects from
                # paired collections, never arbitrary bridge paths or commands.
                collections=sorted(self.engine.sync_collections())
                authorized = bool(collections) and store.db.execute('''SELECT 1 FROM object_refs JOIN versions
                    ON object_refs.id=versions.id WHERE digest=? AND size=? AND collection IN ('''+
                    ','.join('?' for collection in collections)+') LIMIT 1',(digest,size,*collections)).fetchone() is not None
                if not authorized or not store.object_valid(digest,size):
                    raise PeerError('Object is unavailable or unpaired')
                with open(store.object_path(digest),'rb') as source:
                    source.seek(offset)
                    return source.read(CHUNK_BYTES),'application/octet-stream'
        raise PeerError('Unknown protocol endpoint')
