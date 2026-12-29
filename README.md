# AOC 32S5295/78G — Remote Control, Local Cast & REST API (SAPHI OS)

Ferramentas, API REST e documentacao tecnica para controle remoto e transmissao (cast) de videos locais via rede Wi-Fi para Smart TVs AOC 32S5295/78G (TPV / SAPHI OS).

## 1. Arquitetura Descoberta

- SSDP (239.255.255.250:1900/udp): Descobre o IP da TV e a porta TCP dinamica do daemon AwoX.
- DIAL REST API (portas 56790 e 56789): Gerencia aplicativos nativos (YouTube, Netflix, AmazonInstantVideo) e acorda a camada grafica da TV.
- UPnP / DLNA AwoX mediaCTRL 2.1 (porta dinamica /aw): Controla reproducao (AVTransport:1) e audio (RenderingControl:1).
- Servidor HTTP/1.1 Byte-Range (porta 8000+): Entrega o MP4 com suporte a Accept-Ranges: bytes (206 Partial Content).

## 2. Solucoes Tecnicas Implementadas

- Porta Dinamica AwoX: Descoberta automatica via multicast SSDP buscando urn:schemas-upnp-org:device:MediaRenderer:1.
- Gatilho DIAL (Modo Headless AOC_Restart): Enviar POST /apps/YouTube seguido de DELETE /apps/YouTube/run na porta 56789 libera o foco grafico da SAPHI OS para o player nativo abrir na tela.
- DIDL-Lite Escapado: Metadados XML escapados (&lt; &gt; &quot;) com object.item.videoItem e sem atributos extras na tag res.
- IP Local sem Netlink: Obtido via socket UDP virtual ate a TV, contornando bloqueios de permissao do Android/Termux.
- Perfil MP4 Fast Start: H.264 High@4.1 (yuv420p) + AAC Estereo (44100 Hz) com -movflags +faststart.

## 3. Estrutura do Repositorio

- api_server.py: Servidor API REST JSON + RangeHTTPServer integrado (CORS habilitado para front-end).
- cast.py: Orquestrador CLI completo (FFmpeg + RangeHTTPServer + DIAL + UPnP).
- scripts/ssdp_discovery.py: Descoberta dinamica do IP e porta AwoX via SSDP.
- scripts/inject_media.py: Gatilho DIAL + comandos SOAP SetAVTransportURI e Play.

## 4. Instalacao e Uso via CLI

Pre-requisitos no Termux:
pkg update && pkg install python ffmpeg termux-api
pip install rangehttpserver

Transmitir video diretamente:
python3 cast.py /caminho/para/seu_video.mp4

Opcoes: --transcode (forca H.264/AAC), --no-wake (pula gatilho DIAL), --port 8085 (porta HTTP).

## 5. Servidor API REST (api_server.py)

Iniciar o backend:
python3 api_server.py --port 5000 --media-dir /storage/emulated/0/Download

Rotas disponiveis (JSON):
- GET  /api/status            -> Estado (PLAYING, PAUSED_PLAYBACK, STOPPED), position, duration, volume, muted
- GET  /api/discover          -> Forca nova varredura SSDP
- GET  /api/files             -> Lista videos disponiveis no diretorio configurado
- POST /api/cast              -> Body: {"file": "video.mp4", "wake_ui": true} (aceita "url" ou "transcode": true)
- POST /api/play              -> Inicia ou retoma reproducao
- POST /api/pause             -> Pausa reproducao
- POST /api/stop              -> Encerra reproducao
- POST /api/seek              -> Body: {"target": "00:01:30"}
- POST /api/volume            -> Body: {"level": 25} (0 a 100)
- POST /api/mute              -> Body: {"muted": true}
- GET  /api/apps/{AppName}    -> Status do app DIAL (YouTube, Netflix, AmazonInstantVideo)
- POST /api/apps/{AppName}/launch -> Abre o app na TV
- POST /api/apps/{AppName}/stop   -> Fecha o app na TV

---

## 6. Status Atual (Alpha 3 — Funcionamento Parcial)

- **Operacional:** Descoberta SSDP, despertar de UI via DIAL (YouTube/Netflix/Prime Video), cast de arquivos locais MP4, reducao automatica de 1080p para 720p, proxy HTTP/1.1 Byte-Range para URLs externas abertas, controle de volume/mudo, navegador de diretorios e historico persistente com titulo real.
- **Limitacoes conhecidas (Em ajuste / Firmware AwoX mediaCTRL 2.1):** O renderer da TV retorna UPnP Error 710 (Seek mode not supported) para comandos nativos de Seek e Pause em streams HTTP; a retomada exata apos pausa e o seek via corte em tempo real ainda estao em fase experimental.
