import {LightningElement, api} from 'lwc';

export default class BankingContactPanel extends LightningElement {
  @api panelUrl;
  context;
  // An authenticated parent calls this on contact change, token refresh, and disconnect.
  @api setContact(context) {
    this.context = context;
    this.syncPanel();
  }
  syncPanel = () => {
    const frame = this.template.querySelector('iframe');
    if (!frame || !this.panelUrl) return;
    const url = new URL(this.panelUrl);
    if (url.protocol !== 'https:') return;
    const c = this.context;
    frame.contentWindow.postMessage(c ? {type: 'banking-contact', contactId: c.contactId, token: c.token}
      : {type: 'banking-contact-ended'}, url.origin);
  };
  onReady = event => {
    if (this.panelUrl && event.origin === new URL(this.panelUrl).origin &&
        event.source === this.template.querySelector('iframe')?.contentWindow &&
        event.data?.type === 'banking-panel-ready') this.syncPanel();
  };
  connectedCallback() { window.addEventListener('message', this.onReady); }
  disconnectedCallback() { window.removeEventListener('message', this.onReady); }
}
