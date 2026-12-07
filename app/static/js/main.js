/**
 * ANTI MATRIX — Client-Side Interactions, Theme Engine & Dynamic Loaders
 */

// 0. Instant Theme Initialization
(function() {
  const saved = localStorage.getItem('anti_matrix_theme') || 'light';
  document.documentElement.setAttribute('data-theme', saved);
})();

function getSavedTheme() {
  return localStorage.getItem('anti_matrix_theme') || 'light';
}

function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  localStorage.setItem('anti_matrix_theme', theme);
  const toggleBtns = document.querySelectorAll('.theme-toggle-btn');
  toggleBtns.forEach(btn => {
    btn.setAttribute('data-theme-state', theme);
    btn.setAttribute('title', theme === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
    btn.setAttribute('aria-label', theme === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
  });
  // Update theme label in profile dropdown if present
  document.querySelectorAll('.theme-status-label').forEach(label => {
    label.textContent = theme === 'dark' ? 'Dark Mode' : 'Light Mode';
  });
}

function toggleAntiMatrixTheme() {
  const current = document.documentElement.getAttribute('data-theme') || 'light';
  const next = current === 'dark' ? 'light' : 'dark';
  applyTheme(next);
}

document.addEventListener('DOMContentLoaded', () => {
  // Initialize theme button states
  applyTheme(getSavedTheme());

  // Attach theme toggle listeners
  document.querySelectorAll('.theme-toggle-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      toggleAntiMatrixTheme();
    });
  });

  // 1. Mobile Menu Drawer Toggle
  const mobileToggle = document.querySelector('.mobile-toggle');
  const navLinks = document.querySelector('.nav-links');
  const navActions = document.querySelector('.nav-actions');

  if (mobileToggle) {
    mobileToggle.addEventListener('click', () => {
      const isVisible = navLinks.style.display === 'flex';
      navLinks.style.display = isVisible ? 'none' : 'flex';
      if (navActions) navActions.style.display = isVisible ? 'none' : 'flex';
      
      if (!isVisible) {
        navLinks.style.flexDirection = 'column';
        navLinks.style.position = 'absolute';
        navLinks.style.top = '72px';
        navLinks.style.left = '0';
        navLinks.style.width = '100%';
        navLinks.style.background = 'var(--bg-surface)';
        navLinks.style.padding = '1.5rem';
        navLinks.style.borderBottom = '1px solid var(--border-medium)';
      }
    });
  }

  // 2. Dynamic College Department Cascading Loader
  const collegeSelect = document.getElementById('college_id');
  const departmentSelect = document.getElementById('department_id');

  if (collegeSelect && departmentSelect) {
    collegeSelect.addEventListener('change', async (e) => {
      const collegeId = e.target.value;
      if (!collegeId) return;

      departmentSelect.innerHTML = '<option value="">Loading departments...</option>';
      departmentSelect.disabled = true;

      try {
        const response = await fetch(`/auth/api/departments/${collegeId}`);
        const departments = await response.json();

        departmentSelect.innerHTML = '';
        if (departments.length === 0) {
          departmentSelect.innerHTML = '<option value="">No departments found</option>';
        } else {
          departments.forEach(dept => {
            const option = document.createElement('option');
            option.value = dept.id;
            option.textContent = dept.name;
            departmentSelect.appendChild(option);
          });
        }
      } catch (err) {
        console.error('Error fetching departments:', err);
        departmentSelect.innerHTML = '<option value="">Error loading departments</option>';
      } finally {
        departmentSelect.disabled = false;
      }
    });
  }

  // 3. Portal Sidebar Off-Canvas Drawer Toggle
  const sidebar = document.getElementById('portalSidebar') || document.querySelector('.portal-sidebar');
  const toggleBtns = document.querySelectorAll('#sidebarToggleBtn, .sidebar-toggle-btn');
  const closeBtn = document.getElementById('sidebarCloseBtn') || document.querySelector('.sidebar-close-btn');
  const backdrop = document.getElementById('sidebarBackdrop') || document.querySelector('.sidebar-backdrop');

  function openPortalSidebar() {
    const profileContainer = document.getElementById('profileDropdownContainer');
    const profileTrigger = document.getElementById('profileDropdownTrigger');
    const profileMenu = document.getElementById('profileDropdownMenu');
    if (profileContainer && profileContainer.classList.contains('active')) {
      profileContainer.classList.remove('active');
      if (profileTrigger) profileTrigger.setAttribute('aria-expanded', 'false');
      if (profileMenu) profileMenu.setAttribute('aria-hidden', 'true');
    }
    if (sidebar) sidebar.classList.add('is-open');
    if (backdrop) backdrop.classList.add('is-open');
    document.body.classList.add('sidebar-active');
  }

  function closePortalSidebar() {
    if (sidebar) sidebar.classList.remove('is-open');
    if (backdrop) backdrop.classList.remove('is-open');
    document.body.classList.remove('sidebar-active');
  }

  if (toggleBtns.length > 0) {
    toggleBtns.forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (sidebar && sidebar.classList.contains('is-open')) {
          closePortalSidebar();
        } else {
          openPortalSidebar();
        }
      });
    });
  }

  if (closeBtn) {
    closeBtn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      closePortalSidebar();
    });
  }

  if (backdrop) {
    backdrop.addEventListener('click', () => {
      closePortalSidebar();
    });
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && sidebar && sidebar.classList.contains('is-open')) {
      closePortalSidebar();
    }
  });

  // 4. Auto Dismiss Alerts
  const alerts = document.querySelectorAll('.alert');
  alerts.forEach(alert => {
    setTimeout(() => {
      alert.style.opacity = '0';
      alert.style.transition = 'opacity 0.5s ease';
      setTimeout(() => alert.remove(), 500);
    }, 6000);
  });

  // 5. Student Profile Dropdown Navigation
  initProfileDropdown();
});

// Student Profile Dropdown Functionality
function initProfileDropdown() {
  const container = document.getElementById('profileDropdownContainer');
  const trigger = document.getElementById('profileDropdownTrigger');
  const menu = document.getElementById('profileDropdownMenu');

  if (!container || !trigger || !menu) return;

  function openDropdown() {
    container.classList.add('active');
    trigger.setAttribute('aria-expanded', 'true');
    menu.setAttribute('aria-hidden', 'false');
  }

  function closeDropdown() {
    container.classList.remove('active');
    trigger.setAttribute('aria-expanded', 'false');
    menu.setAttribute('aria-hidden', 'true');
  }

  function toggleDropdown(e) {
    e.stopPropagation();
    const isOpen = container.classList.contains('active');
    if (isOpen) {
      closeDropdown();
    } else {
      openDropdown();
    }
  }

  trigger.addEventListener('click', toggleDropdown);

  // Close when clicking outside
  document.addEventListener('click', (e) => {
    if (!container.contains(e.target)) {
      closeDropdown();
    }
  });

  // Close when pressing Escape
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && container.classList.contains('active')) {
      closeDropdown();
      trigger.focus();
    }
  });

  // Keyboard navigation within dropdown
  const menuItems = menu.querySelectorAll('[role="menuitem"]');
  trigger.addEventListener('keydown', (e) => {
    if ((e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') && !container.classList.contains('active')) {
      e.preventDefault();
      openDropdown();
      if (menuItems.length > 0) menuItems[0].focus();
    }
  });

  menu.addEventListener('keydown', (e) => {
    const focusable = Array.from(menuItems);
    const index = focusable.indexOf(document.activeElement);

    if (e.key === 'ArrowDown') {
      e.preventDefault();
      const next = (index + 1) % focusable.length;
      focusable[next].focus();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      const prev = (index - 1 + focusable.length) % focusable.length;
      focusable[prev].focus();
    } else if (e.key === 'Tab') {
      closeDropdown();
    }
  });

  // Close after selecting My Profile or Sign Out
  const profileLink = document.getElementById('dropdownProfileLink');
  const logoutLink = document.getElementById('dropdownLogoutLink');
  if (profileLink) {
    profileLink.addEventListener('click', () => {
      closeDropdown();
    });
  }
  if (logoutLink) {
    logoutLink.addEventListener('click', () => {
      closeDropdown();
    });
  }
}
