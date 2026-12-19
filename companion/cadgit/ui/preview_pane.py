"""The preview pane: a 3D view, a 2D drawing view, an SVG/image view or a message."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QLabel, QStackedWidget, QVBoxLayout, QWidget

from ..preview import Preview


class _ZoomView(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor("#ffffff"))

    def wheelEvent(self, ev):
        f = 1.2 if ev.angleDelta().y() > 0 else 1 / 1.2
        self.scale(f, f)

    def fit(self):
        r = self.scene().itemsBoundingRect() if self.scene() else None
        if r is not None and not r.isEmpty():
            self.fitInView(r.adjusted(-r.width() * .03, -r.height() * .03, r.width() * .03, r.height() * .03),
                           Qt.KeepAspectRatio)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.fit()


def _view_class():
    """A GL view with a depth range sized to the model (pyqtgraph's default 1:1,000,000 range
    loses depth precision on big models, so a building shows holes)."""
    import pyqtgraph.opengl as gl
    from math import radians, tan
    from PySide6 import QtGui

    class ModelView(gl.GLViewWidget):
        model_size = 1.0

        def projectionMatrix(self, region, viewport):
            x0, y0, w, h = viewport
            dist = self.opts["distance"]
            near = max(dist - self.model_size, dist * 0.01)
            far = dist + self.model_size * 2
            r = near * tan(0.5 * radians(self.opts["fov"]))
            t = r * h / w
            left = r * ((region[0] - x0) * (2.0 / w) - 1)
            right = r * ((region[0] + region[2] - x0) * (2.0 / w) - 1)
            bottom = t * ((region[1] - y0) * (2.0 / h) - 1)
            top = t * ((region[1] + region[3] - y0) * (2.0 / h) - 1)
            tr = QtGui.QMatrix4x4()
            tr.frustum(left, right, bottom, top, near, far)
            return tr
    return ModelView


class PreviewPane(QWidget):
    def __init__(self, title: str = ""):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.caption = QLabel(title)
        self.caption.setStyleSheet("color:#555")
        lay.addWidget(self.caption)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.msg = QLabel("Select a file to preview it.")
        self.msg.setAlignment(Qt.AlignCenter)
        self.msg.setWordWrap(True)
        self.msg.setStyleSheet("color:#777; padding:12px")
        self.stack.addWidget(self.msg)
        self.view2d = _ZoomView()
        self.stack.addWidget(self.view2d)
        self.view3d = None   # made on first use: OpenGL may be missing

    # --- states -------------------------------------------------------------------------------
    def message(self, text: str):
        self.msg.setText(text)
        self.stack.setCurrentWidget(self.msg)

    def busy(self, name: str = ""):
        self.message(f"Making preview{' of ' + name if name else ''}…")

    def show_preview(self, p: Preview):
        try:
            if p.kind == "mesh":
                self._mesh(p)
            elif p.kind == "dxf":
                self._dxf(p)
            elif p.kind == "svg":
                self._svg(p)
            elif p.kind == "image":
                self._image(p)
            else:
                self.message(p.message)
        except Exception as e:   # a preview must never take the app down
            self.message(f"Couldn't draw the preview: {e}")

    # --- kinds --------------------------------------------------------------------------------
    def _mesh(self, p: Preview):
        try:
            import numpy as np
            import pyqtgraph.opengl as gl
        except Exception:
            self.message("3D preview needs OpenGL support (pyqtgraph/PyOpenGL).")
            return
        if self.view3d is None:
            self.view3d = _view_class()()
            self.view3d.setBackgroundColor("w")
            self.stack.addWidget(self.view3d)
        v = self.view3d
        for it in list(v.items):
            v.removeItem(it)
        verts, faces = p.vertices, p.faces
        lo, hi = verts.min(axis=0), verts.max(axis=0)
        centre = (lo + hi) / 2
        size = float(np.linalg.norm(hi - lo)) or 1.0
        v.model_size = size
        vv = verts - centre
        # flat shading done here (two-sided Lambert from two lights), so it looks the same on every GPU
        tri = vv[faces]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        l1 = np.array([0.4, -0.6, 0.7]); l1 /= np.linalg.norm(l1)
        l2 = np.array([-0.6, 0.5, 0.3]); l2 /= np.linalg.norm(l2)
        shade = 0.35 + 0.5 * np.abs(n @ l1) + 0.2 * np.abs(n @ l2)
        base = np.array([0.56, 0.66, 0.80])
        fc = np.empty((len(faces), 4), dtype=np.float32)
        fc[:, :3] = np.clip(base * shade[:, None], 0, 1)
        fc[:, 3] = 1.0
        md = gl.MeshData(vertexes=vv, faces=faces, faceColors=fc)
        mesh = gl.GLMeshItem(meshdata=md, smooth=False, shader=None, drawEdges=False)
        mesh.setGLOptions("opaque")
        v.addItem(mesh)
        g = gl.GLGridItem()
        g.setSize(size * 2, size * 2)
        g.setSpacing(size / 10, size / 10)
        g.translate(0, 0, float(lo[2] - centre[2]))
        g.setColor((0, 0, 0, 40))
        v.addItem(g)
        v.setCameraPosition(distance=size * 1.25, elevation=25, azimuth=-60)
        v.opts["center"] = v.opts["center"].__class__(0, 0, 0)
        self.stack.setCurrentWidget(v)

    def _dxf(self, p: Preview):
        import ezdxf
        from ezdxf.addons.drawing import Frontend, RenderContext
        from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration
        from ezdxf.addons.drawing.pyqt import PyQtBackend
        doc = ezdxf.readfile(str(p.path))
        scene = QGraphicsScene()
        scene.setBackgroundBrush(QColor("#ffffff"))
        ctx = RenderContext(doc)
        ctx.set_current_layout(doc.modelspace())
        backend = PyQtBackend(scene=scene)
        cfg = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.BLACK)
        Frontend(ctx, backend, config=cfg).draw_layout(doc.modelspace(), finalize=True)
        self.view2d.setScene(scene)
        self.view2d.resetTransform()
        self.view2d.scale(1, -1)   # DXF Y is up
        self.stack.setCurrentWidget(self.view2d)
        self.view2d.fit()

    def _svg(self, p: Preview):
        from PySide6.QtSvgWidgets import QGraphicsSvgItem
        scene = QGraphicsScene()
        item = QGraphicsSvgItem(str(p.path))
        scene.addItem(item)
        self.view2d.setScene(scene)
        self.view2d.resetTransform()
        self.stack.setCurrentWidget(self.view2d)
        self.view2d.fit()

    def _image(self, p: Preview):
        scene = QGraphicsScene()
        scene.addPixmap(QPixmap(str(p.path)))
        self.view2d.setScene(scene)
        self.view2d.resetTransform()
        self.stack.setCurrentWidget(self.view2d)
        self.view2d.fit()
