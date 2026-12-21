"""Render the project SVG at Windows icon sizes. Run from the repository root."""
from PySide6.QtCore import Qt,QBuffer,QIODevice
from PySide6.QtGui import QImage,QPainter
from PySide6.QtSvg import QSvgRenderer
from pathlib import Path
import struct
assets=Path('src/freedive/winapp/assets')
svg=QSvgRenderer(str(assets/'freedive.svg'))
assert svg.isValid()
def render(size):
 img=QImage(size,size,QImage.Format.Format_ARGB32_Premultiplied)
 img.fill(Qt.GlobalColor.transparent)
 painter=QPainter(img)
 painter.setRenderHint(QPainter.RenderHint.Antialiasing,True)
 svg.render(painter)
 painter.end()
 buffer=QBuffer()
 buffer.open(QIODevice.OpenModeFlag.WriteOnly)
 assert img.save(buffer,"PNG")
 return bytes(buffer.data())
sizes=[16,20,24,32,40,48,64,96,128,256]
header=struct.pack('<HHH',0,1,len(sizes))
data=b''
for size in sizes:
 png=render(size)
 header+=struct.pack('<BBBBHHII',size%256,size%256,0,0,1,32,len(png),6+16*len(sizes)+len(data))
 data+=png
(assets/'freedive.ico').write_bytes(header+data)
Path('docs/freefall.png').write_bytes(render(512))
