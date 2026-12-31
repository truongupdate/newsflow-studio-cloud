# GIAO DIỆN QUẢN LÝ NHÓM - GROUP MANAGER UI

## Mô tả

Đã tạo giao diện quản lý nhóm cho YouTube Manager và Facebook Manager. Giao diện cho phép:

- ✅ Tạo nhóm mới
- ✅ Sửa nhóm (thêm/bớt kênh/trang)
- ✅ Xóa nhóm
- ✅ Gán kênh/trang vào nhóm
- ✅ Lọc theo nhóm
- ✅ Hiển thị số lượng items trong mỗi nhóm

## Files đã tạo

### 1. `app/ui/group_manager_components.py`
Component UI có thể tái sử dụng cho cả YouTube và Facebook:

- **GroupManagerDialog**: Dialog để tạo/sửa nhóm với danh sách checkbox chọn items
- **GroupListWidget**: Widget hiển thị danh sách nhóm với nút Thêm/Sửa/Xóa
- **show_group_manager()**: Function tiện lợi để mở dialog quản lý nhóm

### 2. `demo_group_manager.py`
Script demo để test giao diện:

```bash
python demo_group_manager.py
```

## Cách tích hợp vào YouTube/Facebook Manager

### Bước 1: Import component

```python
from app.ui.group_manager_components import show_group_manager
```

### Bước 2: Thêm nút vào toolbar

```python
manage_groups_btn = QPushButton(tr("youtube_manager", "manage_groups"))
manage_groups_btn.clicked.connect(self.show_group_manager)
toolbar_layout.addWidget(manage_groups_btn)
```

### Bước 3: Implement method show_group_manager

```python
def show_group_manager(self):
    dialog = show_group_manager(
        parent=self,
        namespace="youtube_manager",  # hoặc "facebook_manager"
        get_groups_callback=self.get_groups,
        get_items_callback=self.get_all_channels,  # hoặc get_all_pages
        save_groups_callback=self.save_groups,
    )
    dialog.exec()
```

### Bước 4: Implement các callback methods

```python
def get_groups(self) -> dict[str, list[str]]:
    """Trả về dict: {group_name: [item_id1, item_id2, ...]}"""
    # Load từ file JSON hoặc database
    return self.groups

def get_all_channels(self) -> dict[str, str]:
    """Trả về dict: {channel_id: channel_name}"""
    return {ch.id: ch.name for ch in self.channels}

def save_groups(self, groups: dict[str, list[str]]):
    """Lưu groups vào file JSON hoặc database"""
    self.groups = groups
    self.save_to_file()
    self.refresh_ui()  # Cập nhật lại bảng
```

## Translations đã thêm

Đã thêm đầy đủ các keys vào `app/locales/vi.json`:

### Common keys:
- error, success, confirm, cancel, save

### YouTube/Facebook Manager keys:
- manage_groups
- group_dialog_title
- group_name
- group_channels/group_accounts
- group_add, group_edit, group_delete
- group_name_placeholder
- group_select_channels/group_select_accounts
- group_created, group_updated, group_deleted
- group_name_required
- group_already_exists
- select_group_first
- confirm_delete_group
- assign_items_to_group
- select_group

## Chạy Demo

```bash
# Cài dependencies (nếu chưa có)
pip install PySide6

# Chạy demo
python demo_group_manager.py
```

Demo sẽ mở cửa sổ với 2 nút:
1. **Mở Quản Lý Nhóm YouTube** - Mở dialog quản lý nhóm cho YouTube channels
2. **Mở Quản Lý Nhóm Facebook** - Mở dialog quản lý nhóm cho Facebook pages

## Screenshots Features

### Dialog Quản Lý Nhóm:
- Danh sách các nhóm hiện có (tên + số lượng items)
- Nút "Thêm nhóm", "Sửa nhóm", "Xóa nhóm"

### Dialog Tạo/Sửa Nhóm:
- Input tên nhóm
- Danh sách checkbox để chọn kênh/trang
- Scrollable khi có nhiều items
- Nút "Hủy" và "Lưu"

## Lưu ý khi tích hợp

1. **Lưu trữ dữ liệu**: Cần implement cơ chế lưu groups vào file JSON hoặc database
2. **Refresh UI**: Sau khi sửa groups cần refresh lại table để hiển thị cột "Nhóm"
3. **Filter**: Có thể thêm dropdown filter theo nhóm vào toolbar
4. **Validation**: Component đã có validation cơ bản (tên trống, trùng tên)

## Next Steps

Để hoàn thiện tính năng:

1. ✅ Tạo UI components
2. ✅ Thêm translations
3. ✅ Tạo demo script
4. ⏳ Tích hợp vào YouTubeUploadManagerWidget
5. ⏳ Tích hợp vào FacebookUploadManagerWidget
6. ⏳ Thêm cột "Nhóm" vào bảng channels/pages
7. ⏳ Thêm dropdown filter theo nhóm
8. ⏳ Implement persistence (JSON file)

---

Tạo bởi: Codex AI Assistant
Ngày: 2025
