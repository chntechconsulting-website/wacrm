import React, { useState } from 'react';
import {
  AlertCircle,
  Eye,
  Plus,
  Send,
  Trash2,
} from 'lucide-react';
import { platformAnnouncementsList } from '../mockData';
import { DemoToast, Modal } from '../components/UI';

const Notifications = () => {
  const [announcements, setAnnouncements] = useState(platformAnnouncementsList);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [previewItem, setPreviewItem] = useState(null);

  // Form State
  const [title, setTitle] = useState('');
  const [audience, setAudience] = useState('All Companies');
  const [priority, setPriority] = useState('Info');
  const [body, setBody] = useState('');

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const handleCreateAnnouncement = (e) => {
    e.preventDefault();
    const newAnn = {
      id: `ANN-${String(announcements.length + 1).padStart(3, '0')}`,
      title: title || 'New System Announcement',
      audience: audience,
      audienceBadge: audience,
      priority: priority,
      priorityTone: priority === 'Critical' ? 'danger' : priority === 'Warning' ? 'warning' : 'info',
      status: 'Published',
      author: 'Alex Morgan (Super Admin)',
      date: 'Published just now',
      deliveredCount: 'Delivered to 128 Tenants',
      readCount: '0 Read (0%)',
      body: body || 'Announcement details broadcasted to all active company dashboards.',
    };
    setAnnouncements([newAnn, ...announcements]);
    setCreateModalOpen(false);
    setTitle('');
    setBody('');
    triggerToast(`Demo: Announcement "${newAnn.title}" published.`);
  };

  const handleDelete = (id) => {
    setAnnouncements(announcements.filter((a) => a.id !== id));
    triggerToast('Demo: Announcement removed.');
  };

  const filteredAnnouncements = announcements.filter(
    (a) => statusFilter === 'ALL' || a.status.toUpperCase() === statusFilter.toUpperCase(),
  );

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Platform Announcements &amp; Broadcasts</h2>
          <p>
            Publish system-wide maintenance banners, new feature releases, and operational alerts to tenant dashboards.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={() => setCreateModalOpen(true)}
          >
            <Plus size={16} /> Create Announcement
          </button>
        </div>
      </div>

      {/* Filter Tabs */}
      <div className="sa-filter-bar">
        <div className="sa-tab-pills">
          {['ALL', 'PUBLISHED', 'SCHEDULED'].map((st) => (
            <button
              key={st}
              type="button"
              className={`sa-tab-pill ${statusFilter === st ? 'is-active' : ''}`}
              onClick={() => setStatusFilter(st)}
            >
              {st === 'ALL' ? 'All Broadcasts' : st}
            </button>
          ))}
        </div>
      </div>

      {/* Announcements Listing Cards */}
      <div className="sa-announcements-list">
        {filteredAnnouncements.map((item) => (
          <div key={item.id} className="sa-announcement-card">
            <div className="sa-ann-head">
              <div className="sa-ann-title-group">
                <span
                  className={`sa-badge sa-badge-${item.priorityTone || 'info'}`}
                >
                  {item.priority} Priority
                </span>
                <span className="sa-badge sa-badge-neutral">{item.audienceBadge}</span>
                <span
                  className={`sa-badge ${item.status === 'Published' ? 'sa-badge-success' : 'sa-badge-warning'}`}
                >
                  {item.status}
                </span>
              </div>
              <div className="sa-ann-actions">
                <button
                  type="button"
                  className="sa-btn sa-btn-ghost sa-btn-icon"
                  onClick={() => setPreviewItem(item)}
                  title="Preview Announcement"
                >
                  <Eye size={16} />
                </button>
                <button
                  type="button"
                  className="sa-btn sa-btn-ghost sa-btn-icon is-danger"
                  onClick={() => handleDelete(item.id)}
                  title="Delete Announcement"
                >
                  <Trash2 size={16} />
                </button>
              </div>
            </div>

            <div className="sa-ann-body">
              <h4>{item.title}</h4>
              <p>{item.body}</p>
            </div>

            <div className="sa-ann-foot">
              <div className="sa-ann-meta">
                <span>By {item.author}</span>
                <span className="sa-footer-sep">·</span>
                <span>{item.date}</span>
              </div>
              <div className="sa-ann-delivery">
                <Send size={13} />
                <strong>{item.deliveredCount}</strong>
                {item.readCount !== '—' ? (
                  <span className="sa-read-rate">({item.readCount})</span>
                ) : null}
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Create Announcement Modal */}
      <Modal
        isOpen={createModalOpen}
        onClose={() => setCreateModalOpen(false)}
        title="Create Platform Broadcast Announcement"
        subtitle="Publish announcements to tenant CRM banners and notification centers (Visual Demo)"
      >
        <form onSubmit={handleCreateAnnouncement} className="sa-form">
          <div className="sa-field">
            <label>Announcement Headline *</label>
            <input
              type="text"
              required
              placeholder="e.g. Scheduled Infrastructure Maintenance Window - Sunday 2:00 AM"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Target Audience</label>
              <select
                value={audience}
                onChange={(e) => setAudience(e.target.value)}
              >
                <option value="All Companies">All Companies (128 Tenants)</option>
                <option value="Business & Enterprise">Business &amp; Enterprise Only</option>
                <option value="Trial Users">Active Trial Users Only</option>
                <option value="Company Admins">Company Administrators Only</option>
              </select>
            </div>
            <div className="sa-field">
              <label>Banner Alert Severity</label>
              <select
                value={priority}
                onChange={(e) => setPriority(e.target.value)}
              >
                <option value="Info">Info (Blue notice banner)</option>
                <option value="Warning">Warning (Amber advisory)</option>
                <option value="Critical">Critical (Red emergency alert)</option>
              </select>
            </div>
          </div>

          <div className="sa-field">
            <label>Announcement Details &amp; Body Text *</label>
            <textarea
              rows={4}
              required
              placeholder="Write detailed instructions or information for tenant administrators..."
              value={body}
              onChange={(e) => setBody(e.target.value)}
            />
          </div>

          <div className="sa-checkbox-row">
            <label className="sa-checkbox-label">
              <input type="checkbox" defaultChecked />
              <span>Send push email notification to verified company administrators</span>
            </label>
          </div>

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setCreateModalOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary">
              Broadcast Notice (Demo)
            </button>
          </div>
        </form>
      </Modal>

      {/* Preview Announcement Modal */}
      <Modal
        isOpen={Boolean(previewItem)}
        onClose={() => setPreviewItem(null)}
        title={previewItem?.title || 'Announcement'}
        subtitle={`Target Audience: ${previewItem?.audience} · ${previewItem?.date}`}
      >
        {previewItem ? (
          <div className="sa-ann-preview-box">
            <div className={`sa-alert-banner is-${previewItem.priorityTone || 'info'}`}>
              <AlertCircle size={20} />
              <div>
                <strong>{previewItem.title}</strong>
                <p>{previewItem.body}</p>
              </div>
            </div>
            <div className="sa-ann-stats-bar">
              <span>{previewItem.deliveredCount}</span>
              <span>{previewItem.readCount}</span>
            </div>
          </div>
        ) : null}
      </Modal>

      {/* Demo Toast Notification */}
      <DemoToast
        visible={toastVisible}
        message={toastMessage}
        onClose={() => setToastVisible(false)}
      />
    </div>
  );
};

export default Notifications;
