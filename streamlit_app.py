import os
import streamlit as st
import requests
from typing import List, Dict, Optional
import streamlit.components.v1 as components

# --- Configuration ---
API_BASE_URL = os.getenv("API_URL", "http://localhost:8000")
AUTH_URL = f"{API_BASE_URL}/auth/google/login"

# --- Auth token (from redirect ?token=...) ---
# 1) забираем token из query params (после callback), сохраняем в session_state
if "token" in st.query_params:
    st.session_state["auth_token"] = st.query_params.get("token")
    # чтобы токен не висел в адресной строке
    st.query_params.clear()

def redirect_same_tab(url: str):
    components.html(
        f"""
        <script>
            window.top.location.href = "{url}";
        </script>
        """,
        height=0,
    )

# 2) удобная функция для логаута
def logout():
    st.session_state.pop("auth_token", None)
    st.query_params.clear()


# --- API Client Layer ---
class NotesClient:

    @staticmethod
    def _request(method: str, endpoint: str, **kwargs) -> Optional[requests.Response]:
        try:
            url = f"{API_BASE_URL}/{endpoint}"

            # --- auth headers ---
            headers = kwargs.pop("headers", {}) or {}
            token = st.session_state.get("auth_token")
            if token:
                headers["Authorization"] = f"Bearer {token}"

            resp = requests.request(method, url, headers=headers, **kwargs)
            resp.raise_for_status()
            return resp

        except requests.HTTPError as e:
            # если токен устарел/невалидный — разлогиним
            status_code = getattr(e.response, "status_code", None)
            if status_code in (401, 403):
                st.session_state.pop("auth_token", None)
                st.toast("Сессия истекла. Войдите снова через Google.", icon="🔒")
            else:
                st.toast(f"HTTP ошибка: {e}", icon="🚨")
            return None

        except requests.RequestException as e:
            st.toast(f"Ошибка соединения: {e}", icon="🚨")
            return None

    @classmethod
    def get_all(cls, query: str = "") -> List[Dict]:
        endpoint = "search" if query else "notes/"
        params = {"q": query} if query else {}
        
        resp = cls._request("GET", endpoint, params=params)
        return resp.json() if resp else []

    @classmethod
    def create(cls, title: str, text: str) -> bool:
        resp = cls._request("POST", "notes/", json={"title": title, "text": text})
        return resp is not None

    @classmethod
    def update(cls, note_id: int, title: str, text: str) -> bool:
        resp = cls._request("PUT", f"notes/{note_id}", json={"title": title, "text": text})
        return resp is not None

    @classmethod
    def delete(cls, note_id: int) -> bool:
        resp = cls._request("DELETE", f"notes/{note_id}")
        return resp is not None

# --- State Management Helpers ---

def clear_create_form_keys():
    """чистим форму"""
    st.session_state["create_title_key"] = ""
    st.session_state["create_text_key"] = ""

def handle_create_and_clear():
    """Callback: Создает заметку, выставляет сообщение и очищает форму."""
    title = st.session_state["create_title_key"]
    text = st.session_state["create_text_key"]

    if not title.strip():
        # Устанавливаем флаг предупреждения, которое будет показано на следующем rerun
        st.session_state["__create_warning"] = "Заголовок не может быть пустым"
        return
    
    if NotesClient.create(title, text):
        st.session_state["__toast_message"] = "Заметка успешно создана!"
        clear_create_form_keys()
    else:
        st.session_state["__toast_message"] = "Ошибка создания заметки."

def open_edit_mode(note: Dict):
    st.session_state["edit_mode_id"] = note["id"]
    st.session_state["edit_title"] = note["title"]
    st.session_state["edit_text"] = note["text"]

def close_edit_mode():
    keys = ["edit_mode_id", "edit_title", "edit_text"]
    for k in keys:
        if k in st.session_state:
            del st.session_state[k]

def clear_search_query():
    """Callback: Очищает поле поиска через session_state."""
    if "search_query_key" in st.session_state:
        st.session_state["search_query_key"] = ""

# --- UI Components ---

def render_sidebar():
    """Отрисовка боковой панели создания заметки."""
    if st.session_state.get("__create_warning"):
        st.sidebar.warning(st.session_state.pop("__create_warning"))

    with st.sidebar:
        st.header("📝 Новая заметка")
        # clear_on_submit=False для ручного управления очисткой
        with st.form("create_form", clear_on_submit=False): 
            # Добавляем key, чтобы управлять значением поля из on_click
            title = st.text_input("Заголовок", key="create_title_key") 
            text = st.text_area("Текст", height=150, key="create_text_key")
            
            col1, col2 = st.columns(2)
            
            with col1:
                # Кнопка сохранения использует коллбэк для безопасной мутации состояния
                st.form_submit_button(
                    "Сохранить", 
                    type="primary",
                    on_click=handle_create_and_clear
                )

            with col2:
                # Кнопка очистки использует коллбэк для безопасной мутации состояния
                st.form_submit_button(
                    "Очистить", 
                    on_click=clear_create_form_keys
                )
    
    # Показываем toast-сообщение и перезапускаем скрипт
    if st.session_state.get("__toast_message"):
        st.toast(st.session_state.pop("__toast_message"), icon="✅")
        st.rerun() # Перезапуск для обновления списка заметок и очистки формы

def render_edit_mode(note_id: int):
    """Режим редактирования выбранной заметки."""
    st.info(f"✏️ Редактирование заметки #{note_id}")
    
    initial_title = st.session_state.get("edit_title", "")
    initial_text = st.session_state.get("edit_text", "")

    with st.container(border=True):
        title = st.text_input("Заголовок", value=initial_title)
        text = st.text_area("Текст", value=initial_text, height=200)
        
        col1, col2 = st.columns([1, 6])
        if col1.button("💾 Сохранить", type="primary"):
            if NotesClient.update(note_id, title, text):
                st.toast("Изменения сохранены", icon="✅")
                close_edit_mode()
                st.rerun()
        
        if col2.button("Отмена"):
            close_edit_mode()
            st.rerun()

def render_delete_confirmation(note_id: int):
    """Блок подтверждения удаления."""
    st.warning("Вы действительно хотите удалить эту заметку?")
    col1, col2 = st.columns([1, 6])
    
    if col1.button("🗑 Да, удалить", type="primary", key="confirm_del_btn"):
        if NotesClient.delete(note_id):
            st.toast("Заметка удалена", icon="🗑")
            del st.session_state["confirm_delete_id"]
            st.rerun()
            
    if col2.button("Нет, отмена", key="cancel_del_btn"):
        del st.session_state["confirm_delete_id"]
        st.rerun()

def render_notes_grid(notes: List[Dict]):
    """Отрисовка сетки заметок (Masonry layout)."""
    if not notes:
        st.info("Список заметок пуст.")
        return

    cols = st.columns(3)
    for idx, note in enumerate(notes):
        with cols[idx % 3]:
            with st.container(border=True):
                st.subheader(note["title"])
                preview = note["text"][:150] + "..." if len(note["text"]) > 150 else note["text"]
                st.markdown(preview)
                st.caption(f"🕒 {note['timestamp'].replace('T', ' ')[:16]}")
                
                c1, c2 = st.columns([1, 1])
                if c1.button("✏️", key=f"edit_{note['id']}", help="Редактировать"):
                    open_edit_mode(note)
                    st.rerun()
                
                if c2.button("🗑", key=f"del_{note['id']}", help="Удалить"):
                    st.session_state["confirm_delete_id"] = note["id"]
                    st.rerun()

# --- Main App Execution ---

st.set_page_config(page_title="Notes App", layout="wide", page_icon="📒")

# Custom CSS для шрифтов и отступов
st.markdown("""
<style>
    .stTextArea textarea { font-family: monospace; }
    div.block-container { padding-top: 2rem; }
</style>
""", unsafe_allow_html=True)

st.title("📒 Личный словарь / Заметки")

# --- Login gate ---
if not st.session_state.get("auth_token"):
    st.info("Чтобы пользоваться заметками, войдите через Google.")
    st.markdown(
        f"""
        <a href="{AUTH_URL}" target="_top">
            <button style="
                background-color:#d33;
                color:white;
                padding:0.5rem 1rem;
                border:none;
                border-radius:6px;
                cursor:pointer;
            ">
                🔐 Войти через Google
            </button>
        </a>
        """,
        unsafe_allow_html=True
    )

    # ВАЖНО: ниже ничего не рисуем (ни sidebar, ни поиск, ни список)
    st.stop()

# маленькая кнопка выйти (вверху)
st.button("🚪 Выйти", on_click=logout)

# 1. Sidebar (Creation)
render_sidebar()

# 2. Main Logic Flow
if "edit_mode_id" in st.session_state:
    render_edit_mode(st.session_state["edit_mode_id"])
    st.markdown("---")

if "confirm_delete_id" in st.session_state:
    render_delete_confirmation(st.session_state["confirm_delete_id"])
    st.markdown("---")

# 3. Search & List
st.markdown("Поиск заметок")

col_search, col_actions = st.columns([9, 1])

with col_search:
    st.text_input(
        "Поиск",
        placeholder="Начните вводить...",
        label_visibility="collapsed",
        key="search_query_key"
    )

with col_actions:
    btn_col1, btn_col2 = st.columns(2)

    with btn_col1:
        st.button("🔍", key="search_btn", help="Найти заметки")

    with btn_col2:
        st.button("✖", key="clear_search_btn", on_click=clear_search_query, help="Очистить поиск")

current_query = st.session_state.get("search_query_key", "")
notes_data = NotesClient.get_all(current_query)

render_notes_grid(notes_data)
