describe('Test the rendering of balances and amounts', () => {
    before(() => {
        Cypress.config('includeShadowDom', true)
    })

    it('Total balance', () => {
        cy.selectWallet('Ghost wallet')
        cy.get('#fullbalance_amount').then(($amount) => {
            expect(parseFloat($amount.text())).to.be.gt(19)
        }) 
    })

    it('Unconfirmed balance', () => {
        cy.addHotDevice('Satoshis hot keys','bitcoin')
        cy.addWallet('Funding wallet', 'segwit', 'funded', true, 'btc', 'singlesig', 'Satoshis hot keys')
        cy.selectWallet('Funding wallet')
        cy.get('#btn_send').click()
        cy.get('#recipient_0').find('#address').invoke('val', 'bcrt1qvtdx75y4554ngrq6aff3xdqnvjhmct5wck95qs') 
        cy.get('#recipient_0').find('#amount').type(0.05, { force: true })
        cy.get('#toggle_advanced').click()
        cy.get('.fee_container').find('#fee_option_manual').click()
        cy.get('#fee_manual').find('#fee_rate').clear( { force: true })
        cy.get('#fee_manual').find('#fee_rate').type(5, { force: true }) // Should be a fee of 709 sats.
        cy.get('#create_psbt_btn').click()
        cy.get('body').contains("Paste signed transaction")
        cy.get('#satoshis_hot_keys_tx_sign_btn').click()
        cy.get('#satoshis_hot_keys_hot_sign_btn').click()
        cy.get('#hot_enter_passphrase__submit').click()
        cy.get('#send_tx_btn').click()
        cy.get('#broadcast_local_btn').click()
        cy.visit("/")
        cy.selectWallet('Ghost wallet')
        cy.get('#unconfirmed_amount').then(($amount) => {
            expect(parseFloat($amount.text())).to.be.gt(0).and.to.be.lt(1);
        })      
        cy.get('#unconfirmed_amount').find('.thousand-digits-in-btc-amount').children().each((element) => {
            cy.wrap(element).should('have.text', '0') 
        });
        cy.get('#unconfirmed_amount').find('.last-digits-in-btc-amount').children().each((element) => {
            cy.wrap(element).should('have.text', '0') 
        });
    })

    it('Total balance with all digits', () => {
        cy.selectWallet('Funding wallet')
        cy.get('#fullbalance_amount').find('.thousand-digits-in-btc-amount').should(($amount) => {
            expect($amount.text()).to.match(/^\d{3}$/)
        }).and(($amount) => {
            expect(parseFloat($amount.text())).to.be.gt(0);
        }); 
        cy.get('#fullbalance_amount').find('.last-digits-in-btc-amount').should(($amount) => {
            expect($amount.text()).to.match(/^\d{3}$/)
        }).and(($amount) => {
            expect(parseFloat($amount.text())).to.be.gt(0);
        });
        cy.get('#fullbalance_amount').children().each((element) => {
            cy.wrap(element).should('be.visible')
        })
    })

    it('Total amount of a search with unknown amounts', () => {
        // Liquid rows have no amount in the history
        const unknown = { txid: 'a'.repeat(64), category: null, address: null, amount: null, label: null, confirmations: 1, time: 1644162928, blockheight: 1, wallet_alias: 'liquid' }
        const known = { ...unknown, txid: 'b'.repeat(64), category: 'receive', address: 'bcrt1qyncynwdxmeynk245wa3f4urul3nm2v0ulfueek', amount: 0.5 }
        const searchTotal = (txlist) => {
            cy.intercept('POST', '**/wallets_overview/txlist', { pageCount: 1, txlist: JSON.stringify(txlist) })
            cy.visit('/wallets/wallets_overview/')
            cy.get('tx-table').invoke('attr', 'price', '1000').invoke('attr', 'symbol', '$')
            cy.get('tx-table').find('.search').type('bcrt{enter}')
            cy.get('tx-table').find('.summary-tx-count').should('have.text', `Transactions count: ${txlist.length}`)
            return cy.get('tx-table').find('.summary-amount')
        }
        searchTotal([unknown]).should('have.text', '')
        searchTotal([known, unknown]).should('have.text', 'Total amount: 0.5 ($500) (1 without amount)')
        searchTotal([known]).should('have.text', 'Total amount: 0.5 ($500)')
    })
})
