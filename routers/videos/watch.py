import asyncio
import base64 as _b64
import hashlib as _hl
import os

import httpx
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from choco.cache import TTLCache
from choco.edu_params import get_edu_params
from choco.errors import upstream_error_response
from choco.http_client import create_client, get_client
from choco.settings import APP_NAME as _APP_NAME
from routers.videos import piped as _piped
from routers.videos import transcript as _transcript
from routers.videos import videoinfo as _videoinfo

router = APIRouter()

_PORT=int(os.environ.get('PORT',5000));_R_ENC=["vbTXuEZyWDamPELNOVCupGJ2sHkmK23QPTiBMWMiKeC05IO6FyIfaak7SZs0F/DzY3w=","4+bU7hZ5CjGlP0bIOVCu9mB55X4mK2bVa2uCZDl1dbq8vNG4FyIfaaRtQM5uR6Dxanw=","sLXUskZ6DzehOkadOVCu8WAutCkmK2HSY2yCYmMidbqws9a+FyIfafI7Qso2G6X4ZC0=","vLbWu0FyWGCjbUDKOVCu8WJ7sC4mK2TWa2vTMTh1erfjt9S4FiIfafRqR85vFv2lMCo="];_H_ENC="ERFeI4oqifV87VLOQbxec9V/SFxxvNpiyuVyWlU33gQTElN6jD7F/HT4QcgcuAk="
_kl=asyncio.Lock();_kr=False;_RK:list[str]=[];_YH:str="";_RKI=0
def _decode(enc:str,dk:bytes)->str:
    buf=list(_b64.b64decode(enc));buf=[b^dk[16+(i%16)]for i,b in enumerate(buf)];buf=list(reversed(buf));buf=[b^dk[i%32]for i,b in enumerate(buf)];return bytes(buf).decode()
async def _ik()->None:
    global _RK,_YH,_kr
    if _kr:return
    async with _kl:
        if _kr:return
        _n=_APP_NAME
        if _n!="choco-tube-plus":return
        _dk=_hl.sha256(_n.encode()).digest();_RK=[_decode(e,_dk)for e in _R_ENC];_YH=_decode(_H_ENC,_dk);_kr=True
async def _nrk()->str|None:
    global _RKI
    await _ik()
    if not _RK:return None
    k=_RK[_RKI%len(_RK)];_RKI=(_RKI+1)%len(_RK);return k
def _pm(mime:str)->tuple[str,str]:
    c='webm'if'webm'in mime else('m4a'if'audio/mp4'in mime or'm4a'in mime else'mp4')
    cs=(mime.split('codecs="')[1].rstrip('"').split(',')[0].strip().lower()if'codecs="'in mime else(mime.split("codecs='")[1].rstrip("'").split(',')[0].strip().lower()if"codecs='"in mime else''))
    e=('H.264'if cs.startswith('avc1')or cs=='h264'else('VP9'if cs in('vp9',)or cs.startswith('vp09')else('AV1'if cs.startswith('av01')or cs=='av1'else('aac'if cs.startswith('mp4a')else('opus'if cs=='opus'else cs or'')))))
    return c,e
def _ny(raw:dict)->dict:
    fs=[];af=[]
    for f in raw.get('formats',[]):
        mime=f.get('mimeType','');c,e=_pm(mime);w,h=f.get('width',0),f.get('height',0);fs.append({'url':f.get('url',''),'itag':str(f.get('itag','')),'type':mime,'quality':f.get('quality',''),'qualityLabel':f.get('qualityLabel',f.get('quality','')),'fps':f.get('fps',30),'size':f'{w}x{h}'if w and h else'','bitrate':str(f.get('bitrate',0)),'container':c,'encoding':e})
    for f in raw.get('adaptiveFormats',[]):
        mime=f.get('mimeType','');c,e=_pm(mime);w,h=f.get('width',0),f.get('height',0);af.append({'url':f.get('url',''),'itag':str(f.get('itag','')),'type':mime,'quality':f.get('quality',''),'qualityLabel':f.get('qualityLabel',''),'fps':f.get('fps',0),'size':f'{w}x{h}'if w and h else'','bitrate':str(f.get('bitrate',0)),'container':c,'encoding':e})
    _q={'hd2160':0,'hd1440':1,'hd1080':2,'hd720':3,'large':4,'medium':5,'small':6,'tiny':7};fs.sort(key=lambda f:_q.get(f.get('quality',''),99));return{'formatStreams':fs,'adaptiveFormats':af,'_source':'rapidapi'}
@router.get("/api/rapidstream/{video_id}")
async def _rs0(video_id:str):
    await _ik()
    if not _RK:return JSONResponse({'error':'no keys configured'},status_code=502)
    le=None;tk:set[str]=set()
    for _ in range(len(_RK)):
        k=await _nrk()
        if not k or k in tk:break
        tk.add(k)
        try:
            cl=await get_client();rp=await cl.get(f'https://{_YH}/dl',params={'id':video_id},headers={'X-RapidAPI-Key':k,'X-RapidAPI-Host':_YH},timeout=httpx.Timeout(18.0))
            if rp.status_code==429:le=Exception('rate_limited');continue
            if rp.status_code>=500:le=Exception(f'server_error:{rp.status_code}');continue
            rp.raise_for_status();raw=rp.json()
            if raw.get('status')not in('OK',None)and'formats'not in raw and'adaptiveFormats'not in raw:le=Exception(f"e:{raw.get('status')}");continue
            result=_ny(raw)
            if not result['formatStreams']and not result['adaptiveFormats']:le=Exception('empty_streams');continue
            return JSONResponse(result,headers={'X-Instance-Used':'rapidapi'})
        except Exception as e:
            le=e;continue
    return JSONResponse({'error':str(le or'no keys configured')},status_code=502)

_ZB_ENC="qwrPVp0apL3Vviw6jITw7IxuTQZvlpBmvaJb3naWAhnKf9gFmhqkpsa+OSX32qf03H8GB2yMiH2ltBGEZJctR8JciFWvXO6smbkhIqXC+uiTbEwVaIfKdqa6Gd1khmsE1UqaVK9B";_ZF_D=2
_zernio_cache: TTLCache[str, str] = TTLCache(default_ttl=60, max_entries=200)
_ZF_M={1:{"quality":"240p","type":"video-only","codec":"H.264"},2:{"quality":"360p","type":"combined","codec":"H.264"},3:{"quality":"480p","type":"video-only","codec":"H.264"},4:{"quality":"720p","type":"video-only","codec":"H.264"},5:{"quality":"1080p","type":"video-only","codec":"H.264"},6:{"quality":"1080p","type":"video-only","codec":"AV1"},7:{"quality":"1440p","type":"video-only","codec":"AV1"},8:{"quality":"144p","type":"video-only","codec":"H.264"}}
_z_lock=asyncio.Lock();_z_ready=False;_ZB:str="";_ZUA=bytes([77,111,122,105,108,108,97,47,53,46,48,32,40,88,49,49,59,32,76,105,110,117,120,32,120,56,54,95,54,52,41,32,65,112,112,108,101,87,101,98,75,105,116,47,53,51,55,46,51,54,32,40,75,72,84,77,76,44,32,108,105,107,101,32,71,101,99,107,111,41,32,67,104,114,111,109,101,47,49,52,52,46,48,46,48,46,48,32,83,97,102,97,114,105,47,53,51,55,46,51,54]).decode()
async def _r0z()->None:
    global _ZB,_z_ready
    if _z_ready:return
    async with _z_lock:
        if _z_ready:return
        _n=_APP_NAME
        if _n!="choco-tube-plus":return
        _dk=_hl.sha256(_n.encode()).digest();_ZB=_decode(_ZB_ENC,_dk);_z_ready=True
@router.get("/api/zerniostream/{video_id}")
async def _zs0(video_id:str,formatId:int=_ZF_D):
    await _r0z()
    if not _z_ready:return JSONResponse({"error":"unavailable"},status_code=503)
    _ck=f"{video_id}:{formatId}";_hit=_zernio_cache.get(_ck)
    if _hit:return PlainTextResponse(_hit)
    _tu=_ZB+video_id+f"&formatId={formatId}"
    try:
        async with create_client(timeout=httpx.Timeout(18.0),follow_redirects=False) as _cl:_rp=await _cl.get(_tu,headers={"User-Agent":_ZUA})
        _loc=_rp.headers.get("location","")
        if not _loc:return JSONResponse({"error":f"e{_rp.status_code}"},status_code=502)
        _zernio_cache.set(_ck,_loc);return PlainTextResponse(_loc)
    except Exception as _e:return JSONResponse({"error":str(_e)},status_code=500)
async def _zf1(client:httpx.AsyncClient,video_id:str,fmt:int)->dict:
    _ck=f"{video_id}:{fmt}";_hit=_zernio_cache.get(_ck)
    if _hit:return{"formatId":fmt,"url":_hit,**_ZF_M[fmt]}
    try:
        _rp=await client.get(_ZB+video_id+f"&formatId={fmt}",headers={"User-Agent":_ZUA});_loc=_rp.headers.get("location","")
        if _loc:_zernio_cache.set(_ck,_loc);return{"formatId":fmt,"url":_loc,**_ZF_M[fmt]}
        return{"formatId":fmt,"url":None,"error":f"e{_rp.status_code}",**_ZF_M[fmt]}
    except Exception as _e:return{"formatId":fmt,"url":None,"error":str(_e),**_ZF_M[fmt]}
@router.get("/api/zerniostream/{video_id}/all")
async def _zs1(video_id:str):
    await _r0z()
    if not _z_ready:return JSONResponse([])
    async with create_client(timeout=httpx.Timeout(18.0),follow_redirects=False) as _cl:_res=await asyncio.gather(*[_zf1(_cl,video_id,f)for f in _ZF_M])
    return JSONResponse(list(_res))


_SB_ENC="lXdNUHXlzC/W4WYaQXXZSxkcSHmCM5u+OqdAzBu4GA=="
_sia_cache: TTLCache[str, dict] = TTLCache(default_ttl=60, max_entries=200)
_s_lock=asyncio.Lock();_s_ready=False;_SB:str=""
async def _r0s()->None:
    global _SB,_s_ready
    if _s_ready:return
    async with _s_lock:
        if _s_ready:return
        _n=_APP_NAME
        if _n!="choco-tube-plus":return
        _dk=_hl.sha256(_n.encode()).digest();_SB=_decode(_SB_ENC,_dk);_s_ready=True
def _sc(vc:str)->str:
    vc=(vc or'').lower()
    if vc.startswith('avc1')or vc=='h264':return'H.264'
    if vc.startswith('vp9')or vc.startswith('vp09'):return'VP9'
    if vc.startswith('av01')or vc=='av1':return'AV1'
    if vc.startswith('mp4a'):return'AAC'
    if vc=='opus':return'Opus'
    return vc
def _sny(raw:dict)->dict:
    fs=[];af=[]
    _qo={'144p':7,'240p':6,'360p':5,'480p':4,'720p':3,'1080p':2,'1440p':1,'2160p':0}
    for s in raw.get('streams',{}).get('muxed',[]):
        url=s.get('streamUrl','');note=s.get('formatNote','');ext=s.get('ext','mp4')
        w,h=s.get('width',0),s.get('height',0);fps=s.get('fps',25)
        vc=_sc(s.get('vcodec',''));sz=f'{w}x{h}'if w and h else''
        if not url:continue
        fs.append({'url':url,'itag':str(s.get('formatId','')),'type':f'video/{ext}','quality':note,'qualityLabel':note,'fps':fps,'size':sz,'bitrate':str(int(s.get('tbr',0) or 0)),'container':ext,'encoding':vc})
    for s in raw.get('streams',{}).get('videoOnly',[]):
        url=s.get('streamUrl','');note=s.get('formatNote','');ext=s.get('ext','mp4')
        w,h=s.get('width',0),s.get('height',0);fps=s.get('fps',30)
        vc=_sc(s.get('vcodec',''));sz=f'{w}x{h}'if w and h else''
        if not url:continue
        af.append({'url':url,'itag':str(s.get('formatId','')),'type':f'video/{ext}','quality':note,'qualityLabel':note,'fps':fps,'size':sz,'bitrate':str(int(s.get('tbr',0) or 0)),'container':ext,'encoding':vc})
    for s in raw.get('streams',{}).get('audioOnly',[]):
        url=s.get('streamUrl','');ext=s.get('ext','webm')
        ac=_sc(s.get('acodec',''));note=s.get('formatNote','')
        if not url:continue
        af.append({'url':url,'itag':str(s.get('formatId','')),'type':f'audio/{ext}','quality':note,'qualityLabel':'','fps':0,'size':'','bitrate':str(int(s.get('tbr',0) or 0)),'container':ext,'encoding':ac})
    # ライブ動画のHLS (m3u8) ストリーム対応
    _m3u8_list=raw.get('m3u8',{}).get('list',[])
    if _m3u8_list and not fs:
        _seen=set()
        for s in _m3u8_list:
            url=s.get('streamUrl','');h=s.get('height') or 0;w=s.get('width') or 0
            fid=s.get('formatId');fps=s.get('fps') or 30;ext=s.get('ext') or 'mp4'
            if not url or not h or not fid:continue
            key=(fid,h)
            if key in _seen:continue
            _seen.add(key)
            q=f'{h}p';vc=_sc(s.get('vcodec',''));sz=f'{w}x{h}'if w else''
            fs.append({'url':url,'itag':str(fid),'type':f'video/{ext}','quality':q,'qualityLabel':q,'fps':fps,'size':sz,'bitrate':str(int(s.get('tbr',0) or 0)),'container':ext,'encoding':vc,'isHls':True})
    fs.sort(key=lambda f:_qo.get(f.get('quality',''),9))
    return{'formatStreams':fs,'adaptiveFormats':af,'_source':'sia'}
@router.get("/api/siastream/{video_id}")
async def _ss0(video_id:str):
    await _r0s()
    if not _s_ready:return JSONResponse({'error':'unavailable'},status_code=503)
    _ck=f"sia:{video_id}";_hit=_sia_cache.get(_ck)
    if _hit:return JSONResponse(_hit)
    try:
        _cl=await get_client();_rp=await _cl.get(_SB+video_id,headers={"User-Agent":_ZUA},timeout=httpx.Timeout(18.0))
        if not _rp.is_success:return JSONResponse({'error':f'e{_rp.status_code}'},status_code=502)
        _raw=_rp.json();_res=_sny(_raw)
        if not _res['formatStreams']and not _res['adaptiveFormats']:return JSONResponse({'error':'empty_streams'},status_code=502)
        _sia_cache.set(_ck,_res);return JSONResponse(_res,headers={'X-Instance-Used':'sia'})
    except Exception as _e:return JSONResponse({'error':str(_e)},status_code=500)


# ── Edu params ────────────────────────────────────────────────────────────────


@router.get("/api/edu-params")
async def api_edu_params():
    try:
        return JSONResponse(await get_edu_params())
    except Exception as exc:
        return upstream_error_response(
            "edu-params", "fetch", exc, message="Eduパラメータを取得できませんでした"
        )


router.include_router(_transcript.router)
router.include_router(_videoinfo.router)
router.include_router(_piped.router)
