"""UE Mod Studio - Portable Blender 4.2 / 5.x Addon Entry Point."""

bl_info = {
    "name": "UE Mod Studio",
    "author": "UEModStudio",
    "version": (0, 6, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N) > UE Mod Studio | Properties > Material / Object",
    "description": "极简 EFF 风格 UE5 Mod 工作台：PSK 导入规范化、材质属性覆写、按键切换组、PNG 自动转 UE 与静默 Cook 打包",
    "category": "Import-Export",
}

from . import preferences, properties, ui_panels


def register():
    preferences.register()
    properties.register()
    ui_panels.register()


def unregister():
    ui_panels.unregister()
    properties.unregister()
    preferences.unregister()
